# CHANGELOG

ライブラリのスキーマ、`TAG_SCHEMA_VERSION`、moum player との取り決めを変えたときは、ここに書く。
moum player に関係する行には **「moum player に影響」** と付ける。
取り決めは `tests/test_player_contract.py` で固定している。

## 次の版（未リリース）

- 初めて起動したとき（設定ファイルがないとき）はダークテーマで始まる。すでにテーマを選んでいる人（今ライトの人も）の設定はそのまま。
- **moum player に影響**: 起動中の受け渡し（D-4）。`player_changes` 表（id, kind, rel_path, value, requested_at, source）を足した。
  kind は rating / played / playlist / playlist_delete。moum deck が id の順に反映して消す。不正な行は消し、
  まだ無い曲の行は 30 日、知らない kind は 90 日残す。
- **moum player に影響**: `deck_capabilities` 表（name, version）を足した。開くたびに `('player_changes', 1)` を書く。
- **moum player に影響**: `playlists` に `origin`（既定 'deck'）と `origin_key` を足した。`origin = 'player'` の行は
  `origin_key` ごとに 1 つ（部分一意索引 `playlists_player_key`）。`play_history(track_id, played_at)` に索引を足した。
- rel_path の照合を1つにまとめた（`rescan_requests` も同じ）。Windows では `\` と `/`、大文字小文字の違いを無視して探し直す。

## 2.2.1（2026-12-15）

- パートナー PC 接続: 壊れたデータ（深く入れ子になった JSON の 1 行など）を受けても、接続が「使用中」のまま残らない。
  接続中に想定外のエラーが起きても、次の接続を受けられる。
- パートナー PC 接続: 通信が数秒以上切れて戻ったとき、受信側のマスター出力が一瞬止まらない（欠けた分を一度に飛ばす）。
- パートナー PC 接続: 送信中に「自分のスピーカーは鳴らさない」をオンにしたとき、モニターとマスターが同じ出力の設定でもマスターが鳴らない（プレビューだけ鳴る）。
- コントローラー: 保存したマッピングが読めなくても、抜き差しの監視が止まらない（その機器にだけエラーを出し、ほかの機器は使える）。
  マッピングが読めるようになるか消されると、そのエラーも消える。
- コントローラー: HID 機器を抜いた瞬間に、LED の送信と閉じる処理がぶつかって落ちる恐れをなくした。
- 録音: 遅いドライブでも、録音ファイルが壊れない。止めたあとも書き終わるまで待ってからファイルを閉じる。
  アプリを閉じるときは最大 60 秒、ミックス動画の合成前は最大 120 秒、書き終わるのを待つ。
  「録音を保存しました」は、ファイルを書き終えてから出す。次の録音に前の録音の音が混ざることもない。
- 想定外のエラーを `<app data>/logs/moum_deck.log` に残す。アプリが C の部分で落ちたときは `<app data>/logs/crash.log` に記録する。
- Windows のインストーラー（`moum_deck-<版>-Setup.exe`）を GitHub Actions で作るようにした（`packaging/windows/installer.toml`）。
  AppId・インストール先（ユーザーごと）は今までと同じなので、上書きで更新される。
  同梱の Python は python.org の MD5 で確かめ、sha256 で固定している。
- mac 版の CI は、タグでリリースを下書きとして作る（公開は手で行う）。Windows の Setup.exe も同じ下書きに付く。

## 2.2.0（2026-11-16）

- 録音を終えると、保存先（音の .wav と映像の .mp4）をポップアップで知らせる。
  「エクスプローラーで開く」（macOS は「Finder で表示」）で、ファイルを選んだ状態でフォルダが開く。
- 録音を始めたときと止めたときに、映像も録っているか（音だけか）をステータスバーに出す。
- 映像の準備で想定外のエラーが起きても、黙って止まらずに知らせる（音の録音は続く）。
- ログを `<app data>/logs/moum_deck.log` に残す（1MB ごとに切り替え、3 世代）。
- 新しいアイコン（v03）と起動画面（v02）。起動画面は moum player と同じ作り（角丸・影）で、読み込みの進み具合、ライブラリの接続状態、バージョンを表示する。

- **moum player に影響**: 起動中は `<app data>/moum_deck.lock` を `QLockFile` で持つ（R1）。
  `MOUM_DECK_APP_DATA_DIR` があればその下に置く。異常終了で残ったロックは、次の起動で取り直す。
  外から確かめる側も `setStaleLockTime(0)` にして `tryLock(0)` を呼ぶこと。
- **moum player に影響**: 表 `rescan_requests(rel_path PK, requested_at, source DEFAULT 'player')` を追加した（R2）。
  外部の変更を検知して手が空いたとき、または起動直後に、依頼のあったファイルのタグだけを読み直してから行を消す。
  読み直す列はタグ由来の列だけ。ジャンルはファイルの値を優先する。
  読めなかった依頼は行を残し、約 45 秒後にもう一度試す（player が DB に書き込んだとき、deck の起動時にも試す）。
  ただし、同じ依頼が 5 回続けて失敗したら、依頼は消す（回数は deck の中で数える）。
  USB ストアには依頼を書かないこと。書いても処理されない。
- **moum player に影響**: `tracks` の末尾に `album_artist`、`label`、`catalog_no` を追加した（`TEXT DEFAULT ''`、R3）。
  iTunes の取り込みでは、この 3 列を上書きしない。
- **moum player に影響**: `TAG_SCHEMA_VERSION` を 3 から 4 に上げた（R3）。
  更新後の初回起動で、全曲のタグを 1 回だけ読み直す。曲が多いと時間がかかる。
  USB ストアを書き出すときは、`meta.tag_schema` に `4` を入れること。
- アルバム順の並べ替えで、アルバム名の次にアルバムアーティストを見るようにした。
  同じ名前で別のアーティストのアルバムが、混ざらなくなる。
