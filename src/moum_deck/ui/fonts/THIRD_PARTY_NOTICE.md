# Bundled font: Inter Tight

- Files: `InterTight-Regular.ttf`, `InterTight-Medium.ttf`, `InterTight-SemiBold.ttf`,
  `InterTight-Bold.ttf`, `InterTight-ExtraBold.ttf` (weights 400 / 500 / 600 / 700 / 800,
  static instances as served by Google Fonts).
- Source: https://github.com/rsms/inter-tight (distributed via Google Fonts, `ofl/intertight`)
- Copyright 2022 The Inter Project Authors
- License: SIL Open Font License 1.1 - full text in `OFL.txt` in this folder.

Bundled so the UI renders with the design's typeface (v4 handoff) without any network
access. The font is used unmodified; it is loaded at runtime via
`QFontDatabase.addApplicationFont` (`ui/theme.py`), falling back to the platform sans-serif
if the files are missing.
