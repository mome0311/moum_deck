# CHANGELOG

ライブラリのスキーマ、`TAG_SCHEMA_VERSION`、moum player との取り決めを変えたときは、ここに書く。
moum player に関係する行には **「moum player に影響」** と付ける。
取り決めは `tests/test_player_contract.py` で固定している。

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
