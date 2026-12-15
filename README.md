# moum deck

PC だけで動く DJ ソフトです。手持ちの曲ライブラリを、DJ コントローラー（またはキーボードとマウス）で
ミックスできます。インターネット接続は不要です。

> **English:** moum deck is an offline DJ application for Windows (macOS support in progress) built with
> Python and Qt. It supports the Native Instruments Traktor Kontrol S2 MK3 (HID, with LEDs) and the
> Pioneer DDJ-400 / DDJ-FLX4 out of the box, and any other MIDI / HID controller can be mapped in the built-in
> Controller Setup. 2 or 4 decks, sync, key lock, hot cues, loops, mixer FX, 3-band waveforms,
> library with playlists, recording and setlist image export. The UI is in English, with optional
> Japanese help texts.

---

## 主な機能

- **2 / 4 デッキ**：左右（Columns）と上下（Rows）の2種類のレイアウトがあります。
- **デッキの機能**
  - BPM 自動解析・ビートグリッド、SYNC（倍テン／半テン対応）
  - キーロック、テンポレンジ ±6〜±16％／WIDE
  - ホットキュー8個（CDJ と同じ動き：再生中は飛ぶ、停止中は押している間だけ再生）
  - ループ（ループ中は緑表示）、ビートジャンプ、クオンタイズ
  - ジョグでスクラッチ、ピッチベンド、リワインド（レコードのように減速して止まる）
- **ミキサー**
  - 3バンド EQ、フィルター、ゲイン、マスター／リミッター、クロスフェーダー
  - Mixer FX（Echo / Reverb / Flanger / Crush）：FX ボタンで選び、FILTER ノブの回し具合で掛け具合と効き方が変わります。
  - ヘッドホンキュー
  - レベルメーター：大きくなるとオレンジ、最大付近で赤になります。
- **波形**
  - 3バンドの色分け表示（キック／中音／ハイハット）
  - 1〜128拍のズーム。1〜2拍まで寄せると、キックひとつひとつの形まで見えます。
- **ライブラリ**
  - フォルダのスキャン、iTunes／ミュージック・rekordbox の XML と Traktor の collection.nml の読み込み、USB メモリの自動認識
  - アルバム順の表示、列見出しでの並べ替え、検索
  - 曲はデッキか、画面上部の波形へドラッグして載せられます
  - プレイリスト（ドラッグで追加・並べ替え。デッキの曲名をプレイリストへドラッグしても追加できます）、再生履歴
  - ライブラリの高さはデッキとの境目（細い線）をドラッグして変えられます（レイアウトごとに保存。ダブルクリックで初期の高さ）
  - **ライブラリ表示**（Ctrl+L / ライブラリ右上の FULL）：デッキ・ミキサーを隠してライブラリを画面いっぱいに表示します。上に各デッキの曲名・BPM・残り時間が出て、そこへ曲をドラッグしてロードもできます。Esc か BACK で戻ります（再生は止まりません。この状態は保存されず、起動時は通常表示）
  - BPM／キーの一括解析（裏で実行。進捗表示とキャンセルあり）
- **セトリ画像の書き出し**：プレイリストを SNS 投稿用の画像にします（正方形・縦長・ストーリーズ、ライト／ダーク）。
- **録音**：マスター出力を WAV ファイルに録音できます。
- **Partner PC（2台連携）**：同じネットワークにいる別の moum deck を自動で見つけて PIN で接続し、相手のデッキが流している曲（曲名・BPM・キー・残り時間）を画面で見られます。さらに、片方の PC の音をもう片方へ送って 1 つの出力にまとめられます（外部ミキサー無しの B2B。約 50〜60ms の遅れ）。歯車メニューの Partner PC... で設定します。
- **Mix video（ミックス専用の映像）**：録音と同時に、流している曲とセットリストを映した MP4 を作れます（画面収録ではなく、表示項目を選べる専用映像。ffmpeg が必要）。デッキの曲を表示し、流した曲から順にセットリストへ追加して、最後に完成したセットリストを映します。ヘッダー右上の歯車ボタン（Settings メニュー）の中の Rec settings で設定します。
- **ダークモード**：暗いクラブ向けです。再起動なしで切り替わります。
- **表示サイズ**：画面全体を 70〜125% で表示できます。画面に収まらないときは小さくしてください（Settings › Appearance › Size、再起動で反映）。
- **日本語の説明表示**：説明文・ヘルプ・お知らせだけを日本語にできます。ボタンやメニューは英語のままです。
- **初回セットアップガイド**：コントローラー、音の出力先、割り当て、音楽フォルダの順に案内します。

## 対応環境

| | |
|---|---|
| OS | Windows 10 / 11（動作確認済み）。macOS は対応作業中です（下記「macOS について」） |
| 音声形式 | mp3 / wav / aiff / flac / ogg / opus。AAC(m4a) / ALAC には別途 [ffmpeg](https://ffmpeg.org/) が必要です |
| 出力 | 一般的なオーディオインターフェース、コントローラー内蔵のオーディオ（WASAPI / DirectSound / MME） |

### 対応コントローラー

| 機種 | 接続 | 状態 |
|---|---|---|
| Native Instruments Traktor Kontrol S2 MK3 | HID | 接続するだけで使えます（全操作子の初期割り当てあり）。LED、VU メーター、パッドの色にも対応しています |
| Pioneer DDJ-400 | MIDI | 接続するだけで使えます（公式 MIDI メッセージリストに基づく初期割り当て）。PLAY / CUE / SYNC / ヘッドホン CUE / ループ / パッドモード / パッドの LED、レベルメーターに対応 |
| Pioneer DDJ-FLX4 | MIDI | 接続するだけで使えます（DDJ-400 と同じ配置・同じ MIDI 方式の初期割り当て）。LED・パッドの減光・レベルメーターに対応。内蔵オーディオはマスター 1/2ch、ヘッドホン 3/4ch |
| その他の MIDI コントローラー | MIDI | Controller Setup で割り当てると使えます |
| その他の HID コントローラー | HID | Controller Setup で登録・キャリブレーションすると使えます（LED 出力はありません） |

コントローラーは同時に2台まで使えます（デッキ A·B ／ C·D）。

## インストール（Windows）

1. [Releases](../../releases) から最新のインストーラーをダウンロードします。
2. インストーラーを実行し、起動します。
3. 初回起動時に「Setup guide」が開くので、手順に沿ってコントローラーと音の出力先を設定します。
   - あとから Help › Setup guide… で開き直せます。

## はじめかた

1. **コントローラーを接続する**
   - Settings › Audio & controllers › Devices で、使うデバイスを「Use」にします。
   - オーディオインターフェースが持つ MIDI ポートなど、知らないデバイスは最初から「Ignore」になっています。
2. **音の出力先を選ぶ**
   - Settings › Master output で、メイン出力とヘッドホン（Monitor）を選びます。
   - バッファは「Auto」がおすすめです。音切れが起きると、自動で大きくなります。
3. **曲を読み込む**
   - File › Scan folder… または iTunes / Music の XML を読み込みます。
   - 読み込み元は Settings › Library で一覧・再スキャン・取り外しができます。
4. **曲をデッキに読み込む**
   - 曲をダブルクリック、デッキへドラッグ、またはコントローラーのブラウズノブで読み込みます。
   - BPM・キー・波形は、初めて読み込んだときに自動で解析されます。

### キーボード操作（既定）

| キー | 操作 |
|---|---|
| Q / A | デッキ A 再生・一時停止 / キュー |
| W / S | デッキ B 再生・一時停止 / キュー |
| E / D・R / F | デッキ C・D 再生・一時停止 / キュー |
| 1〜4 / 5〜8 | デッキ A / B のホットキュー |
| Ctrl+= / Ctrl+- | 波形の拡大 / 縮小 |
| Ctrl+Shift+D | ダークモードの切り替え |
| Ctrl+L / Esc | ライブラリ表示に切り替え / 通常表示に戻る |

割り当ては Edit › Key Config… で変更できます。

### コントローラーの便利な操作（S2 MK3）

| 操作 | 機能 |
|---|---|
| SHIFT ＋ ジョグ | 高速サーチ |
| SHIFT ＋ パッド | ホットキューを削除 |
| SHIFT ＋ ブラウズノブ押し込み | デッキの曲を、選択中のプレイリストに追加 |
| GRID ＋ ジョグ（SHIFT ＋ ジョグ） | ビートグリッドの位置合わせ（BPM の微調整） |
| 画面の GRID ＋ グリッド編集バー / 波形ドラッグ | ◀◀ ◀ ▶ ▶▶ で±1/10 ms、SET（再生位置を1拍目に）、BPM ±0.01（Shift で 0.1）、×2 ÷2、UNDO、RESET、RE-ANALYSE。拡大波形を横にドラッグでもずらせる（Shift で細かく） |
| FX 1〜4 → FILTER ノブ | Mixer FX |

## アップデート

moum deck を起動するたびに、[GitHub の Releases](https://github.com/mome0311/moum_deck/releases) に新しいバージョンがないかを確認します。新しいバージョンがあれば「最新版があります。アップデートしますか？」と表示されます。

- お知らせは、moum deck のメインの画面が表示されてから出ます。
- **Update now**: moum deck の画面の中でダウンロードと確認を行い、終わると moum deck がいったん終了して、インストーラーが画面なしで（進行状況だけ表示して）アップデートし、moum deck を起動し直します。再生中・録音中は、先に確認が出ます。
- 設定とライブラリは `%APPDATA%\moum_deck\` に保存されるので、アップデートしても残ります。
- ライブラリ（`local_library.db`）は WAL 方式で開くため、moum deck の起動中は同じフォルダに `local_library.db-wal` と `local_library.db-shm` が増えます（終了すると `-wal` は空になります）。**バックアップは moum deck を終了してから、`%APPDATA%\moum_deck\` フォルダごとコピー**してください。起動中に `local_library.db` だけをコピーすると、`-wal` にある最新の変更が抜け落ちます。
- **Later**: あとで。ヘッダーの「Update available」から、いつでも開き直せます。
- **Skip this version**: そのバージョンは、もう知らせません（さらに新しいバージョンは知らせます）。
- 手動で確認する: ヘルプ › Check for updates...
- 確認をやめる: Settings › Appearance › Updates › Check at start-up を Off にします。

通信先は GitHub（api.github.com と、リリースに添付されたファイルの配布元）だけで、HTTPS で通信します。送るのはアプリ名とバージョン（User-Agent）だけです。ダウンロードするのは、そのリポジトリのリリースに添付されたインストーラーだけで、GitHub がハッシュ値（sha256）を示している場合だけ、それを照合してインストールします（示されていなければ、リリースのページを開くだけです）。

> 配布する側へ: 確認先は `src/moum_deck/updater.py` の `UPDATE_REPO`（`mome0311/moum_deck`）です。リリースは「タグ `vX.Y.Z`（`__version__` と同じ）＋ Inno Setup のインストーラー（`moum_deck-X.Y.Z-Setup.exe` など）を添付して Publish」すれば、各自の moum deck が次の起動時に案内します。Draft と Pre-release は案内しません。

## トラブルシューティング

**オーディオインターフェースがコントローラーとして反応する**
Settings › Audio & controllers › Devices で、そのデバイスを「Ignore」にしてください。

**ヘッドホンから音が出ない／モニター出力のエラーが出る**
- モニター出力に「Windows WDM-KS」のデバイスを選んでいる場合は、同じ機器の WASAPI 版を選んでください。WDM-KS で開けないときは、自動で WASAPI → DirectSound → MME の順に切り替えます。
- S2 MK3 のヘッドホン端子は 3-4ch です。Phones ch を「Auto」か「3-4」にしてください。

**音が途切れる**
Buffer を「Auto」にしてください。音切れが起きると、自動で一段大きいサイズに切り替わります。

**コントローラーが反応しない**
- 他の DJ ソフト（Traktor など）がコントローラーを使っていないか確認してください。
- Settings › Devices で「Use」になっているか確認してください。
- 割り当てがずれる場合は、Controller Setup でキャリブレーションし直してください（Reset to default で初期値に戻せます）。

## macOS について

コードは macOS も想定して作っていますが、配布用のアプリとしてはまだ確認中です。

- S2 MK3（HID）を使うには、macOS 用の hidapi ライブラリと「入力監視」の許可が必要です。
- 配布版は Apple の署名・公証を受けていないため、初回は「Apple では確認できないため、このソフトウェアは開けません」と表示されます。次のどちらかで開けます（2回目からは普通に開けます）。
  - 「OK」で閉じてから、システム設定 › プライバシーとセキュリティ の下のほうにある「このまま開く」を押し、もう一度開いて「開く」を押す。
  - ターミナルで `xattr -dr com.apple.quarantine "/Applications/moum deck.app"` を実行する。
  - macOS 15 以降は、右クリック →「開く」では開けません。
- MIDI コントローラー（DDJ-400 など）と音の出力は、標準のライブラリで動く想定です。

## ソースから実行する

Python 3.11 / 3.12 を推奨します。MIDI・HID のライブラリは、新しすぎる Python 向けのビルド済みパッケージがない場合があるためです。

```bash
python -m venv venv
# Windows: venv\Scripts\activate    macOS: source venv/bin/activate
pip install -r requirements.txt
# Windows: set PYTHONPATH=%CD%\src    macOS: export PYTHONPATH="$(pwd)/src"
python -m moum_deck.main
```

Windows は `run_moum_deck.bat`、macOS は `run_moum_deck.command` でも起動できます。
テストは `pytest tests` で実行できます。画面のないサーバーなどでは `QT_QPA_PLATFORM=offscreen` を付けてください。

設定とライブラリの保存先：

- Windows：`%APPDATA%\moum_deck\`
- macOS：`~/Library/Application Support/moum_deck/`

操作の詳細・トラブルシューティング・開発向けの情報は [README_ja.md](README_ja.md)、設計資料は [docs/](docs/) にあります。

## クレジット・サードパーティライセンス

- **S2 MK3 の HID レポート形式**（ボタン・ノブの位置、LED の値）：
  [sauri1/mixxx-traktor-s2-mk3-hid](https://github.com/sauri1/mixxx-traktor-s2-mk3-hid)
  （MIT License, Copyright (c) 2019 Antti Puranen）を参照しています。
  - 数値のみを参照し、コードはコピーしていません。
  - 全文は `src/moum_deck/controllers/vendor/mixxx_s2mk3/THIRD_PARTY_NOTICE.txt` にあります。
- **DDJ-400 / DDJ-FLX4 の MIDI 番号**：AlphaTheta（Pioneer DJ）公開の
  [DDJ-400 List of MIDI messages](https://downloads.support.alphatheta.com/software_info/dj-controllers/DDJ-400/DDJ-400_MIDI_Message_List_E1.pdf) と
  [DDJ-FLX4 MIDI Message List](https://www.pioneerdj.com/-/media/pioneerdj/software-info/controller/ddj-flx4/ddj-flx4_midi_message_list_j1.pdf) に基づきます。
  DDJ-FLX4 の値は [Mixxx の DDJ-FLX4 マッピング](https://github.com/mixxxdj/mixxx/blob/main/res/controllers/Pioneer-DDJ-FLX4.midi.xml)（GPL-2.0-or-later）とも照合しました（数値のみ。コードはコピーしていません）。
- **hidapi**（Windows 用 DLL を同梱）：[libusb/hidapi](https://github.com/libusb/hidapi)（BSD 3-Clause）
  - 全文は `src/moum_deck/controllers/vendor/hidapi/THIRD_PARTY_NOTICE.txt` にあります。
- **Inter Tight フォント**（同梱）：The Inter Project Authors（SIL Open Font License 1.1）
  - 全文は `src/moum_deck/ui/fonts/OFL.txt` にあります。
- **使用ライブラリ**：PySide6 (Qt for Python, LGPL)、sounddevice / PortAudio、numpy、scipy、
  soundfile / libsndfile、mido、python-rtmidi、hid、mutagen、psutil

Traktor は Native Instruments GmbH、DDJ-400・DDJ-FLX4 と rekordbox は AlphaTheta Corporation の商標です。
moum deck はこれらの企業とは関係のない、独立したソフトウェアです。

## ライセンス

<!-- プロジェクトのライセンスを決めたら、ここに書いて LICENSE ファイルを置いてください -->
（未定）
