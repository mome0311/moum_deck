#!/usr/bin/env bash
# Attach files to the release of a tag, creating it as a DRAFT when there is none yet.
#   attach-to-draft-release.sh <tag> <file>...
# Needs GH_TOKEN (contents: write) and GH_REPO (owner/name). Used by build-mac.yml and
# build-windows.yml; run their release jobs in one concurrency group so two of them never
# create a draft at the same time.
#
# Never publishes: the app's update check reads this repository's latest published release.
set -euo pipefail
tag="$1"; shift
[ "$#" -gt 0 ] || { echo "no files to attach" >&2; exit 1; }

# Look the tag up in the release list, not with "gh release view <tag>" / GET
# releases/tags/{tag}: that endpoint only returns published releases, so a draft made by an
# earlier run would be missed and a second draft created. The list includes drafts.
# RELEASE_ID (optional): the release to use, when the caller has just made it. The list below can
# lag behind a release created a moment ago, and then a second draft would be made.
id="${RELEASE_ID:-}"
if [ -z "$id" ]; then
  id=$(gh api --paginate "repos/$GH_REPO/releases?per_page=100" \
         --jq ".[] | select(.tag_name == \"$tag\") | .id" | sed -n 1p)   # sed reads all input: no SIGPIPE
fi
if [ -z "$id" ]; then
  id=$(gh api -X POST "repos/$GH_REPO/releases" -f tag_name="$tag" -f name="$tag" -F draft=true \
         -f body="Draft with the builds attached. Add the release notes, then publish." --jq .id)
fi
echo "release id: $id"

# Upload by release id through the documented REST upload endpoint, so a draft is addressed
# exactly and nothing depends on how a gh version looks a release up. An asset of the same
# name is deleted first (what "gh release upload --clobber" does).
for f in "$@"; do
  name=$(basename "$f")
  old=$(gh api "repos/$GH_REPO/releases/$id/assets?per_page=100" \
          --jq ".[] | select(.name == \"$name\") | .id")
  if [ -n "$old" ]; then
    gh api -X DELETE "repos/$GH_REPO/releases/assets/$old"
  fi
  enc=$(jq -rn --arg n "$name" '$n | @uri')
  curl -fsS -X POST \
    -H "Authorization: Bearer $GH_TOKEN" \
    -H "Accept: application/vnd.github+json" \
    -H "Content-Type: application/octet-stream" \
    --data-binary @"$f" \
    "https://uploads.github.com/repos/$GH_REPO/releases/$id/assets?name=$enc" > /dev/null
  echo "uploaded $name"
done
