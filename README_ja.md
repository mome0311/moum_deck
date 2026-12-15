# moum deck（利用ガイド・開発ガイド）

moum deck は、手持ちの曲ライブラリをDJコントローラー（またはキーボードとマウス）でミックスできる、
オフラインで動くDJソフトです（Python + PySide6）。インターネット接続なしで全機能が動きます
（アップデートの確認だけは GitHub に接続します。無効にもできます）。

この文書は、まず GitHub Releases のインストーラーで使う人向け（§1〜§6）、次に開発者向け（§7〜§8）の順で
書いています。簡単な紹介は `README.md` にあります。

- 1. 概要と主な機能
- 2. インストール
- 3. はじめかた
- 4. 画面と操作
- 5. トラブルシューティング
- 6. macOS の状況
- 7. 開発者向け
- 8. ライセンスとクレジット

---

## 1. 概要と主な機能

- **2 / 4 デッキ**：ヘッダーの「2 Decks / 4 Decks」で切り替え。画面レイアウトは **Columns**（ミキサーの左右にデッキ）と
  **Rows**（1デッキ＝全幅1行）の2種類（選択は保存されます）。
- **デッキ**：BPM・キーの自動解析とビートグリッド、SYNC（マスターデッキへのテンポ・拍合わせ。倍・半テンポの曲は近い方に合わせる）、
  キーロック、テンポレンジ（±6 / ±8 / ±10 / ±16 / WIDE。既定 ±8）、クオンタイズ、ホットキュー（8個）、ループ、ビートジャンプ、
  ジョグ（スクラッチ・ピッチベンド・リワインド・高速サーチ）。
- **グリッド編集**：ビートグリッドの位置・BPM を画面またはコントローラーで調整して曲ごとに保存。
- **ミキサー**：3バンドEQ、フィルター、ゲイン、チャンネルフェーダー、クロスフェーダー、マスターノブ＋リミッター、ヘッドホンキュー、
  レベルメーター、**Mixer FX**（Echo / Reverb / Flanger / Crush）。
- **3バンド波形**：低域・中域・高域を色分け表示。1〜128拍までズームでき、1〜2拍まで寄せるとキックの形まで見えます。
- **ライブラリ**：フォルダのスキャン、iTunes / ミュージックの `Library.xml` 取り込み、rekordbox の `rekordbox.xml` と Traktor の `collection.nml` 取り込み、USBメモリの自動認識、プレイリスト、再生履歴、
  ADDED（追加日）列、ソース管理（Settings › Library）、検索、BPM・キーの一括解析。
- **セットリスト画像の書き出し**（SNS投稿用）、**録音**（マスター出力をWAVへ）、**ダークモード**、**日本語の説明表示**、
  **初回セットアップガイド**、**自動アップデート**（GitHub Releases）。
- **コントローラー**：Traktor Kontrol S2 MK3（HID。工場出荷マッピング・LED出力つき）、Pioneer DDJ-400 / DDJ-FLX4（MIDI。公式 MIDI メッセージリストに基づく組み込みの初期割り当て・LED）、
  その他のMIDI / HIDコントローラー（Controller Setup で割り当て・キャリブレーション）。同時に2台まで（デッキ A·B / C·D）。
  Settings › Devices の **Use / Ignore** で、コントローラーとして使うデバイスを選べます。

対応音声形式は mp3 / AAC(m4a) / ALAC / wav / aiff / flac / Ogg Vorbis（.ogg .oga）/ Opus（.opus）です。

---

## 2. インストール

### 2-1. インストーラー（Windows。通常はこちら）

1. このリポジトリの **Releases** から最新のインストーラー（`.exe` / `.msi`）をダウンロードする。
2. 実行してインストールし、起動する。
3. 初回起動時に「Setup guide」が開きます（§3）。

以後の新しいバージョンは、起動時に自動で確認されます（§4-10）。

ffmpeg は、AAC(m4a) / ALAC を使う場合だけ必要です（下記）。

### 2-2. ソースから実行する

動作環境：Windows 10/11（動作確認済み）。macOS は §6 を参照。

**Python 3.11 または 3.12 を推奨**します。依存パッケージの `python-rtmidi`（MIDI）と `hid`（HID）はネイティブ拡張を含み、
新しすぎる Python（開発機の 3.14 で確認）には配布済みビルド（wheel）がなく、コンパイラが無い環境では
`pip install` が失敗することがあります。

```
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
set PYTHONPATH=%CD%\src
python -m moum_deck.main
```

macOS / Linux 系のシェルでは `source venv/bin/activate` と `export PYTHONPATH="$(pwd)/src"` に読み替えます。

ランチャー `run_moum_deck.bat`（Windows）/ `run_moum_deck.command`（macOS）は、venv の作成と依存のインストールまで行って起動します。
`requirements.txt` の一括インストールが失敗した場合は、段階的に切り替えます。

| 順 | ファイル | 使えるもの |
|---|---|---|
| 1 | `requirements.txt` | すべて |
| 2 | `requirements-nomidi.txt` | `python-rtmidi` なし。HID（S2 MK3 など）は使えるが、MIDIコントローラーは使えない |
| 3 | `requirements-core.txt` | MIDI・HIDとも使えない（キーボード操作とライブラリは使える） |

コントローラーが必要なら、Python 3.11/3.12 を使うか、コンパイラ（Windows: Visual Studio Build Tools）を入れて
`pip install -r requirements.txt` をやり直してください。

### 2-3. ffmpeg（m4a / ALAC のときだけ）

- wav / aiff / flac / ogg / opus は `soundfile`（libsndfile）で再生します。mp3 も通常は libsndfile で読み、読めない mp3・ogg・opus だけ ffmpeg を使います。
- **AAC(m4a) / ALAC のデコードには、`ffmpeg` が PATH 上に必要**です。無いと、これらのファイルはライブラリに表示されません
  （アプリは落ちません）。ffmpeg の有無は起動ごとに1回調べるので、入れたあとは再起動してください。
- Windows では https://www.gyan.dev/ffmpeg/builds/ などから入手して PATH に追加します。

---

## 3. はじめかた

### 3-1. セットアップガイド

初回起動時に自動で開きます。手順は Welcome → Controller → Audio output → Mapping → Library → Done の6ステップです。
Skip setup / Finish で完了として記録され、以後は自動では開きません（既に設定済みの既存ユーザーにも自動では開きません）。
**Help › Setup guide…** からいつでも開き直せます。以下は、ガイドの内容を手作業でやる場合の説明です。

### 3-2. コントローラーとデバイス（Use / Ignore）

1. コントローラーをUSB接続すると自動で認識されます。既知の機種（S2 MK3、DDJ-400、DDJ-FLX4）はすぐ使えます。
2. オーディオインターフェースなどが持つ**未知のMIDIポートは、誤ってコントローラー扱いしないよう、最初は Ignore** です。
   使いたい新しいMIDI機材は **Settings › Audio & controllers › Devices** で **Use** にします。
3. 未知の機材（や、割り当てを変えたい機材）は **Controller Setup**（Settings の「Calibrate…」または Edit › Controller Setup…）で
   割り当てます（§4-9）。結果は保存され、次回接続時に自動で復元されます。
4. コントローラーが抜けても、そのデッキは再生を続け、挿し直すと自動で復帰します。

### 3-3. 音の出力先

**Settings › Audio & controllers › Master output** で、コントローラーごとに次を選びます。マスター出力にするコントローラーは1つだけ選びます
（全デッキの音がそのコントローラーのメイン出力から出ます）。

- **Output**：メイン出力のオーディオデバイス。
- **Monitor**：ヘッドホン（キュー）用のデバイス（任意）。既定は「(monitor: same as output device)」。
- **Phones ch**：ヘッドホンのチャンネル。Auto は、4ch以上のデバイスなら 3-4、それ以外は 1-2。
  S2 MK3・DDJ-400・DDJ-FLX4 はヘッドホン端子が 3-4ch、背面のマスター端子が 1-2ch です。音が出ないときは 1-2 / 3-4 を切り替えてください。

ヘッドホンの鳴らし方は2通りあります。

- **別チャンネル／別デバイスに出す**：4ch以上のデバイスの 3-4ch（S2 MK3 など）、または Monitor に別のデバイスを指定。
- **同じ出力を共有する**：Monitor を Output と同じデバイスにすると、キュー音がマスター出力にミックスされます
  （ヘッドホンのキュー/マスター比とボリュームのノブで調整）。2chだけのデバイスや、スピーカー1組しかないときに使えます。
  この共有ミックスはマスター出力担当のコントローラーだけが対象です。録音にはマスター音だけが入り、キュー音は入りません。

モニターのデバイスが開けないときも、メイン出力の再生は続きます（§5）。

### 3-4. バッファとサンプルレート

**Settings › Audio buffer**（Audio & controllers ページ内）：

- **Auto（既定）**：デバイスのホストAPIに応じた開始サイズ（ASIO / Core Audio 128、WASAPI・DirectSound・WDM-KS 256、MME 512 など）から始め、
  10秒間に2回以上の音切れが起きると、自動で次のサイズ（最大2048）へ上げます。サイズは下がりません。
  上げたとき（自動調整）はステータスバーに表示されます。
- 固定する場合は 64 / 128 / 256 / 512 / 1024。小さいほどジョグやフェーダーの反応が速くなります。
- **サンプルレート**：44.1 / 48 kHz（反映は再起動後）。

### 3-5. 曲を読み込む（スキャン）

- **File › Scan folder…** で曲フォルダを指定、または **File › Import iTunes/Music…** で `Library.xml` を指定します。
  Windows の iTunes では「ファイル › ライブラリ › ライブラリを書き出す…」で `Library.xml` を作れます。
- **File › Import rekordbox XML…** で rekordbox の `rekordbox.xml` を読み込めます（rekordbox の「ファイル › Collection を xml 形式でエクスポート」で作れます）。
  タグ・BPM・キー・レーティング・ビートグリッド・ホットキュー A〜H（色と名前）・保存ループ・プレイリストを引き継ぎます。
  プレイリストのフォルダは「フォルダ名 / プレイリスト名」という名前になります。メモリーキューと、途中でテンポが変わる曲の2つ目以降のテンポはまだ引き継げません。
  moum deck で付けたキュー・直したグリッド・レーティングは上書きしません。このPCにファイルがない曲は飛ばし、件数を表示します。
- **File › Import Traktor collection (NML)…** で Traktor の `collection.nml`（「書類 / Native Instruments / Traktor 〈版〉」フォルダ内）を読み込めます。
  rekordbox と同じ決まりで、タグ・BPM・キー・レーティング・ビートグリッド（最初のグリッドマーカー）・ホットキュー 1〜8・保存ループ・プレイリストを引き継ぎます。
  Traktor はキューの色を保存しないので、パッドの色になります。スマートリストと Traktor 自身の _LOOPS / _RECORDINGS は読み込みません。
- 同じフォルダの再スキャンでは、前回から変わっていないファイルは再読み込みを省略するので、2回目以降は速くなります。
- スキャンと取り込みはバックグラウンドで行われ、ライブラリの見出しの下に進捗（件数・曲名・CANCEL）が出ます。
- 取り込み元は **Settings › Library** に一覧が出ます（フォルダ、iTunes/Music、USBドライブ）。Rescan / Re-import / Remove ができます。
  Remove はそのソースの読み込みをやめ、他のソースに含まれない曲をライブラリ（とプレイリスト・キューなど）から外します。
  **音楽ファイルには触れません。**
- 以前のバージョンで作ったライブラリは、更新後の最初の起動時にソース一覧を曲のパスから復元します。
  共通フォルダ単位の推定なので、広めのフォルダとして表示されることがあります。
- 曲は初めてデッキに載せたときに、BPM・キー・波形が自動で解析されます。まとめて解析するには、ライブラリ右上の **ANALYZE ALL**
  （File › Analyze all (unanalysed)）、または曲を複数選択して右クリック「Analyze selected」。低優先度のバックグラウンドで1曲ずつ行い、
  進捗から中断できます。

---

## 4. 画面と操作

メニューバーは File / Edit / Workspace / Help の4つです。

| メニュー | 項目 |
|---|---|
| File | Scan folder… / Import iTunes/Music… / Import rekordbox XML… / Import Traktor collection (NML)… / Analyze all (unanalysed) / Export library as CSV… / Export setlist image… / Export play history image… / Start / stop recording / Exit |
| Edit | Controller Setup… / Key Config… / Settings… |
| Workspace | 2 Decks / 4 Decks / Columns layout (1a) / Rows layout (1b) / Waveform zoom in・out / Library view / Dark mode / Language |
| Help | Setup guide… / Check for updates… / About moum deck / macOS permissions… |

### 4-1. ヘッダー

左からタイトル（デッキ数）、コントローラーの接続状態（識別色のドット付き）、デッキ数とレイアウトの切替、MASTER OUT、BUFFER、時計、
**● Rec**（録音）、歯車ボタン（**Settings** メニュー）。新しいバージョンがあるときは「Update available」も出ます。
画面幅が狭いと、重要度の低い項目から省略されます。

### 4-2. デッキと波形

- 各デッキに、曲名・BPM・キー・拡大波形（3バンド）・全体波形・ジョグ・ホットキュー／ループ／ビートジャンプのパッド・テンポフェーダー・
  テンポレンジなどが並びます。デッキに載っている曲は、ライブラリの「#」列に識別色のデッキ文字が出ます。
- **SYNC**：マスターデッキのBPMに合わせ続けます（両方再生中なら拍の位置も）。マスターは一番長く再生しているデッキ（再生中がなければ
  最初に読み込んだデッキ）で、停止・曲の入れ替え・取り出しがあると次のデッキへ自動で移ります。マスターには「MASTER」、同期中のデッキには
  「SYNC → A」のように追従先が表示されます。
- **テンポフェーダー（ソフトテイクオーバー）**：SYNC や画面操作でテンポを変えたあとは、実機のフェーダーをそのテンポの位置まで動かすまで
  実機フェーダーは効きません（フェーダーの揺れでテンポが戻るのを防ぐため）。
- **ホットキュー**：空きパッドを押すとその位置を登録（1〜8）。登録済みのパッドは、再生中なら押すとその位置へ飛んで再生を続け、
  停止中なら押している間だけその位置から再生し、離すと戻って止まります。コントローラーで作ったキューもライブラリに保存されます。
- **ループ**：ループが有効な間は、波形上の範囲・デッキの表示・ループ長のパッドが緑で表示されます。
- **ジョグ**：上面に触れて回す＝スクラッチ。触れずに回すと、再生中はピッチベンド、停止中は音を出しながら前後に移動します（リワインド）。
  **SHIFT ＋ ジョグ＝高速サーチ**（4倍）。止めるとリワインドはレコードのように減速して止まります。
- **波形のズーム**：拡大波形の上でマウスホイール、または Workspace › Waveform zoom in / out（Ctrl+= / Ctrl+-）。
  段階は 1 / 2 / 4 / 8 / 12 / 16 / 24 / 32 / 48 / 64 / 96 / 128 拍（既定16拍）。保存されます。
- 画面の SYNC / KEY LOCK / ループ操作などはデッキ上のボタンで、キーボードやコントローラーと同じ動作になります。


**ホットキューのマウス操作**: HOT CUE モードのパッドは、空きパッドをクリックで再生位置に設定、設定済みパッドをクリックでジャンプ（停止中は押している間だけ再生）。パッドにカーソルを乗せると右上に「×」が出て、クリックで削除（Shift+クリックでも削除）。右クリックで移動・名前変更・色の変更・削除。拡大波形のキューマーカー（三角）はドラッグで移動でき（Q ON なら拍にスナップ、Shift を押しながらで自由に）、右クリックで同じメニュー、波形の何もない所をダブルクリックすると空いているパッドにキューを追加します。

### 4-3. グリッド編集

デッキの **GRID**（コントローラーなら GRID ボタン）をONにすると、ジョグがビートグリッドの前後移動になり、
**SHIFT ＋ ジョグ**で BPM の微調整になります（画面のジョグでは Shift＋ドラッグ）。このとき、デッキの下部にグリッド編集バーが出ます
（パッドの場所。2デッキの Columns 表示ではループ行の場所）。

| ボタン | 動作 |
|---|---|
| ◀◀ ◀ ▶ ▶▶ | グリッドを −10 / −1 / +1 / +10 ms ずらす |
| SET | 再生位置を小節の頭（1拍目）にする（BPMはそのまま） |
| BPM − / + | 0.01 刻み（Shift を押しながらで 0.1）。再生位置の拍は動かない |
| ×2 / ÷2 | 解析が倍・半分のテンポを拾ったときの補正 |
| UNDO | 直前の編集を戻す |
| RESET | 解析時のグリッドに戻す |
| RE-ANALYSE | その曲を再解析して置き換える |

- 「128.00 BPM · +12 ms」のような表示は、現在のBPMと、解析時のグリッドからのずれです。
- GRID中は、拡大波形を横にドラッグしてもグリッドをずらせます（Shift＋ドラッグで細かく）。拍の線は実線、小節の頭は赤い太線で、
  拍番号 1-2-3-4 が付くので、キックとの合い具合を見ながら調整できます。
- 調整したグリッドは、動かし終えて約0.5秒後に自動で保存されます（曲の入れ替えや終了時は即時）。SYNC中のデッキは相手の拍に追従し続けます。

### 4-4. ミキサーと Mixer FX

- 各チャンネルに TRIM（ゲイン）、3バンドEQ、FILTER、チャンネルフェーダー、キュー（PFL）ボタン、レベルメーター。
  メーターは -6dBFS 以上でオレンジ、-1dBFS 以上（クリップ付近）で赤になります。
- クロスフェーダー：画面のクロスフェーダーは全デッキペアに効きます。各コントローラーの実機クロスフェーダーは、そのコントローラーの2デッキだけに効きます。
- MASTER：マスターノブと LIMITER のオン/オフ。
- **Mixer FX**：FX ボタンで Echo / Reverb / Flanger / Crush のどれか1つを選んで待機させ（押しただけでは音は変わりません。もう一度押すと解除）、
  各チャンネルの **FILTER ノブを中央から回した量**だけ、そのチャンネルにエフェクトがかかります（中央＝オフ。左右どちらでも、フィルターと一緒にかかる）。
  回す量で効き方自体も変わります（Echo＝繰り返し回数、Reverb＝部屋の広さ、Flanger＝うねりの深さ、Crush＝ビット数・サンプルレート）。
  Echo / Flanger はテンポに同期します。画面ミキサーの FX 欄からも選べます。FX はヘッドホンのキュー音にも掛かります。

### 4-5. ライブラリとライブラリビュー

- 画面下部に常時表示：左＝SOURCES / PLAYLISTS / HISTORY、中央＝曲リスト、右＝選択曲の詳細。
- **曲を載せる**：ダブルクリックでデッキAに載る。曲の行を任意のデッキ、または画面上部の波形（A / B …の各段）へドラッグ＆ドロップ、
  右クリック「Load to deck …」、またはコントローラーのブラウズ操作（§4-9、§4-11）でも載せられます。
- **並べ替え**：既定は**アルバム順**（アルバム → ディスク/トラック番号 → 曲名）。列見出し（TITLE / ARTIST / ALBUM / BPM / KEY / GENRE / RATING / TIME / ADDED）を
  クリックで昇順、もう一度で降順（大文字小文字を区別せず、数字は数値順、空欄は常に末尾）。「#」見出しで既定の並びに戻ります。選んだ並びは次回起動後も保持されます。
  **ADDED** はファイルの追加日（iTunes取り込みはiTunesの追加日、それ以外はファイルがPCに作成された日）で、最初のクリックは新しい順です。
- アーティスト・アルバム・トラック番号は、ファイルのタグ（MP3・AIFF・WAV・FLAC・M4A・Ogg・Opus）から読みます。
- **ライブラリの高さ**：デッキ領域とライブラリの間の細いバーをドラッグして変更します（レイアウト × デッキ数ごとに記憶。ダブルクリックで初期の高さ）。
- **Library view**（Workspace › Library view、**Ctrl+L**、ライブラリ右上の FULL）：デッキ・ミキサー・波形を隠して、ライブラリを画面いっぱいに表示します。
  上に各デッキの曲名・BPM・残り時間のストリップが出て、そこへ曲をドラッグしても載せられます。Esc、右上の BACK、もう一度 Ctrl+L で戻ります。
  再生・音・コントローラーは止まりません。この状態は保存されず、起動時は通常表示です。
- **Export library as CSV…**：現在のライブラリ一覧をCSVとして書き出します。
- **USBメモリ**：挿すと自動で検出され、そのメモリ上の曲も表示されます。ホットキュー・ループ・ビートグリッド・プレイリストはUSBメモリ自体に保存されるため、
  別のPCに挿し直しても引き継がれます。

### 4-6. プレイリストと再生履歴

- PLAYLISTS の「+ New playlist」で作成。曲の行（検索結果・複数選択も可）を左のプレイリストへドラッグ＆ドロップするか、一覧の「Add to playlist」で追加します
  （すでに入っている曲は無視）。右クリックで Rename / Delete / Export setlist image… ができます（Delete しても曲自体は消えません）。
- **デッキに載っている曲を追加**：デッキの文字（A / B …）か曲名をつかんで、左のプレイリストへドラッグ＆ドロップします。
  プレイリストを開いているときは、曲リストへドロップしても追加できます（末尾に追加）。Library view のデッキ表示からもドラッグできます。
- プレイリストを開くと曲は**プレイリスト順**で表示され、行のドラッグ（複数選択可）、または **Alt+↑ / Alt+↓**・右クリックの「Move up / Move down」で順番を入れ替えられます
  （保存されます。見出しで並べ替え中や検索中は不可）。右クリックの「Remove from playlist」、または Delete / Backspace で外せます。
- **HISTORY** は再生履歴です。
- **コントローラーからの追加**：デッキに載っている曲を、Traktor の「プレパレーションリスト」のようにプレイリストへ入れられます（§4-9、§4-11）。
  追加先は、左のサイドバーで選択中のプレイリスト → 無ければ直近に使った/作ったもの → プレイリストが1つも無ければ「Prepare」を自動作成。
  追加するとステータスバーに「Added …」、重複は「already in …」と出ます。

### 4-7. 録音

- ヘッダーの **● Rec**（または File › Start / stop recording）で、マスター音をWAVに録音します。押すとすぐ、
  設定したフォルダに `moum_deck_YYYYMMDD_HHMMSS.wav` で録音を始めます（ボタンに経過時間が出ます）。もう一度押すと停止します。
  フォルダが使えないときだけ保存先を尋ねます。
- 保存先は **Settings › Audio & controllers › Recording**（既定はミュージックフォルダ内の `moum deck recordings`）。Choose folder… / Open folder / Use default があります。
- **ヘッドホンのキュー音は録音に含まれません**（マスター出力だけ）。ディスクの書き込みが追いつかないときは、ステータスバーに破棄したブロック数が出ますが、再生には影響しません。

#### 録音と同時に映像（Mix video）／Rec settings

- 歯車ボタンの **Rec settings** から、**録音の保存先フォルダ**と、下の映像の設定をまとめて変えられます（保存先は次の録音から変わります）。

- ヘッダー右上の **歯車ボタン › Rec settings**（または File › Rec settings…） で「Record a video with ● Rec」をオンにすると、● Rec で録音を始めたときに、同じ名前の `.mp4`（音声入り）も作ります。
  アプリの画面を録るのではなく、ミックス専用の映像を moum deck が描きます。操作画面は映りません。
- 映像に出す内容を選べます：デッキに載っている曲（ジャケット画像・曲名・アーティスト・BPM・キー）、経過時間、セットリスト。
  サイズは横長 1920×1080 / 縦長 1080×1920 / 正方形、テーマはダーク／ライト、タイトルも自由に付けられます。
  曲名は省略（…）せず、折り返して、収まらないときは文字を小さくして全部表示します。画面の左上には moum deck のロゴが入ります（Rec settings の「moum deck logo」でオフにできます。オフにすると最後の moum deck ロゴ画面も付きません）。
- **いま流れている曲のジャケット**が、画面の左下の角から広がる大きな円で出ます（再生中でフェーダーが最も上がっているデッキの曲）。円はデッキの盤面と同じ回転（33.3rpm × テンポ）を基準に回ります。速さは Rec settings の「Jacket spin speed」で変えられます（既定 50%、100% = デッキと同じ、0 = 回さない。プレビューも同じ速さで回ります）。映像は 24fps です。曲が変わるときは約 0.8 秒のフェードで切り替わります。円には曲ファイルの元の画像を使うので、大きくてもぼやけません。デッキのカードはその手前に重なります。ジャケットが無い曲では出ません。
- **配色**は Rec settings の「Colors」で変えられます。ダーク／ライトのテーマを土台に、背景・カード・文字・補助文字・デッキの色（A・B と C・D）・線の色を、色を選んで上書きします（選ばなかった色はテーマのまま。Reset colors で全部戻せます）。プレビューにすぐ反映され、最後の画面にも同じ配色が使われます。
- 歯車のメニューの **Rec settings** を選ぶと、この設定ダイアログが開きます。
- **回るジャケットの形**は Rec settings の「Jacket style」で選べます：**Cover**（ジャケットそのまま）／**Record**（黒いレコード盤。溝と光の反射があり、中央のラベルがジャケット）／**CD**（印刷されたデザイン面。ジャケットが盤全体に印刷され、中央は印刷のない銀色のハブと穴）。どれも盤面と同じ速さで回り、曲が替わるときはフェードで切り替わります。
- **レイアウトは自由に動かせます。**Rec settings の左下の「Edit layout」をオンにすると、プレビュー上にパーツ（Title and logo／Elapsed time／Decks／Setlist／Jacket）の枠が出ます。枠の中をドラッグすると移動、右下の角の四角（ジャケットは円の右端の四角）をドラッグすると大きさが変わります。ドラッグを離すと、プレビューがその位置で描き直されます。位置と大きさは横長・縦長・正方形のサイズごとに保存され、「Reset layout」で今のサイズだけ初期位置に戻せます。パーツの文字は枠の大きさに合わせて小さくなります（省略はしません）。デッキのカードは、セットリストがまだ空のあいだは、動かしていなければ全幅で表示される従来どおりです。
- 映像中の **SETLIST の見出しの下の線**は、録音しているミックスの音に合わせて揺れます（線の見た目はそのまま、両端は固定）。無音のときはまっすぐです。最後のセットリスト画面の線は揺れません。
- **ロードしただけの次の曲は映りません。**曲は、そのデッキで最初に再生して音が出た時点から表示します（ヘッドホンだけで聴いている間は出ません）。一度出た曲は、一時停止しても次の曲をロードするまで残ります。
- 既定ではデッキにロードしている曲を表示します。**CUE を押していて、チャンネルの縦フェーダーが下がっている**デッキは、
  まだ客に聴かせていない曲として映像に出しません。フェーダーを上げて音が出始めると、曲名とジャケットが現れます。
- **セットリスト**は、デッキで **30 秒以上再生した曲**（ヘッドホンだけで聴いていた間は数えません）を流した順に追加していきます。同じ曲は二度載りません。キューを聞いただけの曲は載りません。
- **終わり方**：録音を止めると、映像は ①完成したセットリスト（既定 8 秒、0 で無し）→ ②自分のロゴ（設定した場合のみ）→ ③画面中央に小さめの moum deck のロゴと名前（ロゴは画面幅の約 1 割）、の順に切り替わって終わります。
  自分のロゴは Rec settings の「Your logo」で画像（png / jpg など）を選びます。ロゴ画面ごとの秒数（1〜10 秒、既定 3 秒）も設定できます。
- **Playlist set in advance** にプレイリストを選ぶと、そのプレイリスト名が映像のタイトルになります（Title を入れた場合は Title が優先）。
  リストはプレイリストの並びではなく、実際に流した曲で作られます。
- 映像の作成には **ffmpeg が必要**です（m4a 再生に使うものと同じ）。無いときは、Rec settings の中の **Install ffmpeg** ボタンで入れられます。
  Windows では gyan.dev の公開ビルドをダウンロードし、公開されているチェックサムで検証してから、moum deck 専用のデータフォルダへ ffmpeg.exe だけを置きます（PC のほかの場所は変更しません）。
  macOS では Homebrew があれば `brew install ffmpeg` を実行し、無ければダウンロードページを開きます。インストール後すぐに映像を録画できます（m4a の曲はライブラリへ再起動後に表示されます）。
  無いまま録音したときは音声だけを録音し、その旨を表示します。
  録音の WAV も残ります。停止後に映像を仕上げるので、保存完了のメッセージが出るまで少し待ちます（終了時は完了を待ちます）。

### 4-8. セットリスト画像・再生履歴画像

- **File › Export setlist image…**（またはプレイリストの右クリック、一覧右上の SETLIST IMAGE…）。サイドバーで選択中のプレイリストが対象で、
  未選択ならプレイリストを選ぶ小窓が出ます。
- プレビューを見ながら、サイズ（Square 1080×1080 / Portrait 1080×1350 / Story 1080×1920）、テーマ（Light / Dark）、サブタイトル
  （既定は今日の日付。会場名などに変更可）、BPM・キーと曲番号の表示を切り替え、**Save PNG…** で保存、**Copy to clipboard** でコピーします。
- 曲が多いと行間を自動で詰め、それでも収まらないときは複数枚（「1/2」「2/2」。保存名は `名前_1.png`、`名前_2.png`）に分割します
  （クリップボードにコピーされるのは1枚目）。日本語の曲名はOSの日本語フォントで描画します。
- **File › Export play history image…** は、直近の再生セッション（3時間以内の連続した再生）の画像版です。

### 4-9. Controller Setup（コントローラーの登録とキャリブレーション）

Settings の「Calibrate…」、または Edit › Controller Setup… で開く全画面ページです。S2 MK3 は工場出荷マッピングがあるので、
通常は不要です。DDJ-400 / DDJ-FLX4 の割り当てを変えたいときや、その他の機材、割り当てを変えたいときに使います。

1. ヘッダーのセグメントで接続中のコントローラーを選びます。未登録のHID機材は「Register HID device…」から登録します
   （キーボード・マウス等は一覧に出ません）。
2. HID機材は、選んだ直後の2秒間「Hands off the controller」と出るので触らずに待ちます（勝手に変化し続けるバイトを覚えて誤検出を防ぐため。「Measure idle」でやり直せます）。
3. 2D図でパーツをクリック → 右パネルの **STEPS** に従って操作し、各ステップで「Capture」。最後のステップを Capture すると自動で保存されます。
   - フェーダー：一番下 → 一番上（テンポ・クロスフェーダーは＋中央のクリック位置）
   - ノブ：左いっぱい → 中央のクリック位置 → 右いっぱい
   - ジョグ：触らない → 上面に手を置く → 時計回りに1回転（ティック数を計測）
   - ボタン・パッド：「Start press test」→ 押して離す
   - 未割り当てのパーツは、ステップ中に動かした操作から割り当てが自動検出されます（HIDは生レポートの差分、MIDIは最初に届いたメッセージ）。
   - 最小値と最大値が近すぎる（振れ幅の50%未満）場合は保存せずエラーにして、取り直しを促します。
4. **OPTIONS**：フェーダー＝端のデッドゾーン・向き、ノブ＝センターの吸着、ジョグ＝感度・向き、ボタン＝LEDテスト。
5. 図の右上のドット：黒＝キャリブレーション済み、点線＝未。「Reset to default」（または右クリック）で割り当てとキャリブレーションを消します
   （S2 MK3 は工場出荷の割り当てに戻ります）。結果は即座に保存されます。
6. 左上に受信メッセージ数が出ます。操作しても0のままなら、USBの抜き差しや、他のDJソフトが機材を掴んでいないかを確認してください。

**曲選び（ブラウズ）**：「BROWSE」ノブを割り当てると、ノブでライブラリの選択行を上下でき、押し込むとそのコントローラーの止まっているデッキへ読み込みます。
各デッキの「LOAD」ボタンを割り当てれば、選択中の曲をそのデッキへ直接読み込めます。

**プレイリストに追加**：**SHIFT ＋ LOAD**（S2 MK3 は **SHIFT ＋ ブラウズノブ押し込み**）で動作します。
Controller Setup の「+LIST」（S2 MK3 図では FLUX ボタン）に別のボタンを割り当てることもできます。

コントローラー図は模式図で、実機のボタン配置を正確に再現したものではありません。

### 4-10. Settings の構成

ヘッダー右上の **歯車ボタン**を押すとメニューが開きます。ここから Settings の各ページ（Audio & controllers / Library / Analysis / Appearance）へ直接飛べるほか、Rec settings（録音まわりの設定）、Controller Setup、Key Config も開けます。Settings（Edit › Settings… からも開けます）は全画面ページで、**Done** で適用して戻ります。4つのページがあります。

| ページ | 内容 |
|---|---|
| Audio & controllers | Master output / Audio buffer・Sample rate / Controllers and decks（担当デッキ A·B / C·D、Identify＝その機材のLEDを2秒点滅、Calibrate…）/ Devices（Use / Ignore）/ Deck layout / macOS permissions / Recording |
| Library | 取り込み元の一覧（フォルダ・iTunes/Music・rekordbox・Traktor・USB）。+ Add folder… / Import iTunes / Music library… / Import rekordbox library… / Import Traktor collection… / Rescan / Re-import / Remove |
| Analysis | 解析についての説明（曲は初回ロード時にバックグラウンドで解析される） |
| Appearance | Theme（Light / Dark）/ Language / Size / Updates / Pad colours |

- **Size**：画面全体の表示サイズ（70〜125%）。ウィンドウが画面に収まらないときは小さくします（例：1366×768 のノートPCは 80%）。
  次回の起動から反映されます（環境変数 `QT_SCALE_FACTOR` を自分で設定している場合はそちらが優先）。
- **Language**：English / 日本語（Workspace › Language でも切替。再起動不要、保存される。初回起動だけOSの言語に従う）。
  日本語にするのは**説明文・ヘルプ・ツールチップ・操作手順・状態メッセージ・ダイアログ本文だけ**です。ボタン・メニュー・見出し・列名・選択肢などの短いラベルは
  英語のままです（ハードウェアの表記と揃えるため）。
- **Theme**：ダークは暖かいチャコール地に低輝度のクリーム文字で、暗いクラブ向けです（Ctrl+Shift+D でも切替。既定はライト）。
- **Pad colours**：パッドはモードごとに1色（HOT CUE＝赤、LOOP＝緑、BEAT JUMP＝紫が既定）で、画面のパッドとコントローラーのパッドLEDに同じ色を使います。
  「Hot cue colours」を「Per cue」にすると、ホットキューはキューごとの色になります。
  S2 MK3 のパッドは固定パレットなので、選んだ色に最も近い色で光ります。
- **Updates**：起動時の確認のオン/オフ（Check at start-up）と、Check now（手動確認）。

**アップデート**（確認先は GitHub Releases の `mome0311/moum_deck`。インストール版・ソース実行とも同じ）

- moum deck を起動するたびに確認し、新しい版があれば**メインのウィンドウが表示されてから**「最新版の moum deck X があります。アップデートしますか？」を出します。
- **Update now**：moum deck の画面の中で、リリースのインストーラー（`moum_deck-<版>-Setup.exe`）をダウンロードし、sha256 を照合します。
  終わると moum deck がいったん終了し、インストーラーを**画面なし**（`/SILENT`。進捗だけ表示）で実行します。インストールが終わると、
  インストーラーが moum deck を自動で起動し直します。次の起動時に「Updated to moum deck …」と表示されます。
- 再生中・録音中は先に確認が出ます（ダウンロード中に再生を始めた場合は、「Restart and update」を押すまで待ちます）。
  **Later**（ヘッダーの「Update available」から開き直せる）、**Skip this version** もあります。
- 通信先は `api.github.com` と、そのリポジトリのリリース添付ファイルだけ（HTTPS）。前回の結果を覚えておき、変わっていなければ
  GitHub の回数制限（同じ回線から1時間60回）を使わずに確認します。
- 設定・ライブラリ・解析キャッシュは `%APPDATA%\moum_deck\` にあり、インストール先には書きません。アップデートやアンインストールでは消えません。
- 問題が起きたときは、ログを見てください（録画が始まらなかった理由なども残ります）。Windows: `%APPDATA%\moum_deck\logs\moum_deck.log`、macOS: `~/Library/Application Support/moum_deck/logs/moum_deck.log`（1MB で切り替わり、3 世代まで残ります）。
  ログには録音のパスなど、ユーザー名を含む場所が書かれます。人に見せるとき（GitHub の Issue など）は伏せてください。
- ライブラリ（`local_library.db`）は WAL 方式で開くため、起動中は `local_library.db-wal` / `local_library.db-shm` が増えます（終了時に `-wal` の内容を本体へ書き戻して空にします）。
  **バックアップは moum deck を終了してから、フォルダごと**コピーしてください。起動中に `local_library.db` 単体をコピーすると、`-wal` にある最新の変更が抜け落ちます。

### 4-11. キーボードショートカット

| キー | 動作 |
|---|---|
| Q / A | デッキA 再生・一時停止 / キュー |
| W / S | デッキB 再生・一時停止 / キュー |
| E / D | デッキC 再生・一時停止 / キュー |
| R / F | デッキD 再生・一時停止 / キュー |
| 1〜4 | デッキA ホットキュー 1〜4 |
| 5〜8 | デッキB ホットキュー 1〜4 |
| Ctrl+= / Ctrl+- | 波形の拡大 / 縮小（Workspace メニュー） |
| Ctrl+L | Library view の切り替え |
| Esc | Library view を抜ける |
| Ctrl+Shift+D | ダークモードの切り替え |
| Alt+↑ / Alt+↓ | プレイリスト内で曲を上へ / 下へ |

デッキ操作のキーは **Edit › Key Config…** で変更できます。割り当てられる操作は Play / Pause・Cue・Sync・Key Lock・Hot Cue 1〜4（デッキごと）です。

### 4-11b. Partner PC（2台連携：相手の状態を見る）

2人の B2B で PC を 2 台使うときに、**同じネットワーク（LAN ケーブル直結または同じ Wi-Fi）にいる別の moum deck を見つけて接続し、相手のデッキが今何を流しているか**を、自分の画面で見られます（インターネットは使いません）。さらに、**片方の PC の音をもう片方へ送って 1 つの出力にまとめる**こともできます（外部ミキサー無しの B2B）。設計は `docs/PJ_moum_deck_05_TWO_PC_DESIGN.md`。

- 歯車のメニューの **Partner PC...** を開き、「Look for other moum deck PCs on this network」をオンにします（初期はオフ。オンの間だけ、この PC の名前がネットワークに知らされます）。2 台ともオンにすると、お互いが一覧に出ます。
- 相手を選んで **Connect**。**初回だけ**、接続された側の画面に 6 桁の PIN が出るので、接続した側でその PIN を入力します（3 回まで。間違えると、その PC からの接続は 30 秒断ります）。一度ペアリングした PC どうしは、次から PIN なしで再接続できます（Forget pairing で忘れさせられます）。
- つながると、ヘッダーの下に **PARTNER** の帯が出て、相手の各デッキの曲名・アーティスト・BPM・キー・残り時間が見えます。相手と**同じ曲**を読み込んだデッキには「SAME TRACK」が出ます。ヘッダー右の小さな点は、灰色＝相手を探している、緑＝接続中です。
- 相手との接続が切れても、自分の音は止まりません。帯が消えるだけです。
- **音声を 1 台にまとめる**: つながったら、Partner PC のダイアログの **Audio** で、片方の PC は「**Send my audio to the partner**」、もう片方は「**Receive the partner's audio**」を選びます（両方が送る、または両方が受け取るにすると、音は流れません。ループを防ぐためです）。つないだだけでは音は流れず、毎回選び直します。
  - 受け取る側では、相手の音が**自分のマスター出力に混ざります**（リミッター、録音、Mix video にもそのまま効きます）。ヘッダーの下の帯の右に **REMOTE** の音量スライダー、**M**（ミュート）、**CUE**（ヘッドホンで聴く）が出ます。
  - 送る側は、「While sending, keep this PC's speakers silent」をオンにすると、自分のスピーカーは鳴らさず、ヘッドホンだけで聴けます。
  - 受け取る側には、相手の音が**約 50〜60 ミリ秒遅れて**届きます（ネットワークとバッファの分。避けられません）。ダイアログに、バッファ量、欠けたパケット、不足の回数、2 台の PC のクロックのずれが出ます。
  - 2 台の PC の音声クロックは別々なので、少しずつずれます。受け取る側が、再生の速さを**ごくわずかに（最大 0.3%）**自動で調整して追い続けます。サンプルレートが違う PC どうし（44.1k と 48k）でも、変換して混ぜます。
  - パケットが欠けたときは、短く（約 1.5 ミリ秒）フェードしてから無音を挟み、次をフェードインして、クリック音を出しません。Wi-Fi で乱れるときは、バッファを自動で最大 120 ミリ秒まで増やします。可能なら**有線**をおすすめします。
- **ファイアウォール**: 初回、Windows では通信を許可するかの確認が出ます（「プライベートネットワーク」で許可してください）。macOS では「ローカルネットワークへのアクセス」の許可が必要なことがあります。
- 通信は、PIN で確認した相手とだけ行い、すべてのメッセージに署名が付きます（内容は暗号化しません。流している曲名が分かるだけです）。
- 実機では **未確認** の点: Windows と Mac のあいだの接続、Wi-Fi での安定性、ファイアウォールや macOS の許可の出方、2 台の実際のオーディオインターフェースで 1 時間流したときの音切れ・遅延（ここでの試験は、模擬のずれ ±300ppm を 10 分間、ループバックの通信、実時間の通しで確認）。

### 4-12. コントローラー別の操作

#### Traktor Kontrol S2 MK3（HID）

接続するだけで、次の割り当てで使えます（工場出荷マッピング）。Controller Setup で個別に上書きもできます。

| 操作子 | 動作 |
|---|---|
| PLAY / CUE / SYNC / KEY LOCK | 再生・一時停止 / キュー（押している間プレビュー）/ SYNC / キーロック |
| ジョグ | 触れて回す＝スクラッチ。触れずに回す＝ピッチベンド（停止中はリワインド）。SHIFT＋ジョグ＝高速サーチ |
| GRID | グリッド編集のオン/オフ。ON中はジョグ＝グリッド移動、SHIFT＋ジョグ＝BPM微調整 |
| HOTCUES / SAMPLES ボタン | パッドのモード切替（HOTCUES＝ホットキュー、SAMPLES＝ループ長パッド） |
| パッド（ホットキューモード） | 空きパッドで登録、登録済みで呼び出し。**SHIFT＋パッドで削除** |
| パッド（ループモード） | 1/4・1/2・1・2・4・8・16・32 拍のループ |
| LOOP エンコーダー | 回す＝ループ長（1/32〜32拍）を変更（ループ中ならその場で長さが変わる）。押す＝その長さでループのオン/オフ |
| MOVE エンコーダー | 回す＝ループ長ぶんビートジャンプ。押す＝ループに戻る / 抜ける（RELOOP） |
| BROWSE エンコーダー | 回す＝ライブラリの選択行を移動。押す＝そのデッキへ読み込み（LOAD）。**SHIFT＋押す＝そのデッキの曲をプレイリストへ追加** |
| 左右の PFL（ヘッドホンキュー）| そのチャンネルをヘッドホンへ送る |
| 左右の SHIFT | 他の操作子との組み合わせ（上記）。どちらのSHIFTでも効く |
| QUANTIZE | 両デッキのクオンタイズのオン/オフ |
| FX 1〜4 → FILTER ノブ | Echo / Reverb / Flanger / Crush を選んで待機 → FILTER ノブを回した量だけエフェクトがかかる |
| テンポフェーダー、チャンネルフェーダー、TRIM、EQ（HI/MID/LOW）、FILTER、クロスフェーダー、ヘッドホンのMIX / VOLUME | 画面のミキサーの同じ操作に対応 |

- **LED**：PLAY / CUE / KEYLOCK / SYNC / GRID / PFL / QUANTIZE / FX / HOTCUES・SAMPLES の各ボタン、チャンネルのレベルメーター、パッドの色に対応しています。
  Settings の「Identify」でその機材のLEDを2秒点滅させられます。
- マスター音量ノブは機材側の設定のため、割り当てていません。
- 実機で確認済みなのは、入力レポートの形式、左PLAY・左CUE・右PLAY、LED出力レポートです。残りの入力は、参考にしたマッピング（§8）の値で組み込んでおり、
  効き方がおかしい操作子があれば Controller Setup で再キャリブレーションしてください。

#### Pioneer DDJ-400 / DDJ-FLX4（MIDI）

どちらも接続するだけで使えます。2機種は同じ配置・同じ MIDI 方式なので、割り当てはほぼ共通です
（番号の出典は §8。違いは下表の「4 BEAT」の行だけです）。ずれる場合は Controller Setup で上書きできます。

| 操作子 | 動作 |
|---|---|
| PLAY/PAUSE・CUE・BEAT SYNC | 再生・一時停止 / キュー / SYNC。SHIFT＋BEAT SYNC＝テンポレンジ切り替え |
| ジョグ（天面・側面） | 天面に触れて回す＝スクラッチ。触れずに回す＝ピッチベンド（停止中はサーチ）。SHIFT＋ジョグ＝高速サーチ |
| TEMPO スライダー | テンポ（14bit の高分解能） |
| IN / OUT | ループの開始点 / 終了点。SHIFT＋IN / OUT＝ループを半分 / 2倍 |
| CUE/LOOP CALL ◀ / ▶ | ループを半分 / 2倍 |
| 4 BEAT | **DDJ-FLX4**：4 BEAT/EXIT（4拍ループ／ループ解除）。**DDJ-400**：RELOOP/EXIT＝リループ／解除、LOOP IN 長押し＝4拍ループ |
| パッドモード | HOT CUE / BEAT LOOP（1/4〜32拍）/ BEAT JUMP（−16〜+16拍）。コントローラー側のモードにアプリが追従します（SAMPLER などアプリにないモードは無反応） |
| パッド | HOT CUE：未設定なら設定、設定済みならジャンプ。SHIFT＋パッド＝ホットキュー削除 |
| TRIM・EQ（HI/MID/LOW）・CFX（FILTER）・チャンネルフェーダー・クロスフェーダー | 画面のミキサーの同じ操作（14bit） |
| ヘッドホン CUE / SHIFT＋CUE | チャンネルのキュー（PFL）/ BPM タップ |
| HEADPHONES MIX | キュー／マスターの比率 |
| ロータリーセレクター / LOAD | 回す＝ライブラリ移動、押す＝空いているデッキへロード。LOAD＝そのデッキへロード。SHIFT＋LOAD（または SHIFT＋押す）＝プレイリストに追加 |
| BEAT FX ON/OFF | Mixer FX の1番目（Echo）のオン／オフ |
| SHIFT | 上記の SHIFT 操作 |

- **MASTER LEVEL と HEADPHONES LEVEL は割り当てていません**。本体のアナログ音量そのものなので、アプリ側でも下げると二重に効くためです
  （必要なら Controller Setup で割り当てられます）。BEAT FX の SELECT / LEVEL/DEPTH / CH SELECT、SMART CFX / SMART FADER、MASTER CUE、
  SAMPLER などアプリに対応機能がない操作子も未割り当てです。
- **LED**：PLAY / CUE / SYNC / ヘッドホン CUE / ループ（4 BEAT/EXIT・RELOOP/EXIT）/ パッドモードボタン / パッド（モードごとのノート、SHIFT 面も）/
  BEAT FX ON/OFF。入力と同じノートへ 0x7F（点灯）/ 0x00（消灯）を返す方式です。DDJ-FLX4 はパッドの減光（ベロシティ 0x20）も使います。
  チャンネルのレベルメーターは CC 0x02（0〜127）で送ります。
- **オーディオ**：内蔵オーディオインターフェースは 4ch で、マスターが 1/2ch、ヘッドホンが 3/4ch です。
  セットアップガイドは本体のデバイスを提案するので、Headphones は「同じデバイス」のままにしてください（Phones ch は Auto＝3-4）。
- **DDJ-FLX4 の初期化メッセージ**：接続時に SysEx（`F0 00 40 05 00 00 04 05 00 50 02 F7`）を1回送り、フェーダー・ノブの現在位置を報告させます
  （Mixxx の DDJ-FLX4 スクリプトで解析された値。公式リストには載っていません）。
- **実機での確認は未実施**です（下記「実機で確認すること」）。旧バージョンで DDJ-400 の割り当てを Controller Setup で保存していた場合は、
  その保存内容（旧版の誤った番号を含む）が優先されます。Controller Setup の Reset to default で初期値に戻してください。

実機で確認すること（ハードウェアがないため未検証）：ジョグの回転方向と感度、TEMPO の向き（値が小さい側＝遅い）、14bit の MSB→LSB の順序、
SHIFT＋LOAD（0x68 / 0x7A）とループ関連ボタンの番号（DDJ-FLX4 は公式リストを取得できず DDJ-400 の番号と Mixxx で照合）、
LED の点灯（特にパッドモードボタン、SHIFT 面のパッド、減光、レベルメーターの目盛り）、初期化 SysEx の効果、Windows / macOS でのポート名。

#### その他のMIDI / HIDコントローラー

Controller Setup で割り当てます。MIDI は最初に届いたメッセージ、HID は生レポートの差分から割り当てを検出します。
**LED出力に対応しているHID機材は S2 MK3 だけ**です（HIDには共通の形式がなく、機種ごとに異なるため）。

---

## 5. トラブルシューティング

**オーディオインターフェースがコントローラーとして反応する**
Settings › Audio & controllers › Devices で、そのデバイスを **Ignore** にしてください。未知のMIDIポートは最初から Ignore ですが、
過去に Use にした場合などはここで戻せます。

**ヘッドホンから音が出ない／モニター出力のエラーが出る**
- Monitor に「Windows WDM-KS」のデバイスを選んでいる場合は、同じ機器の **WASAPI**（または MME / DirectSound）版を選んでください。
  開けないときは、自動で同じデバイスの WASAPI → DirectSound → MME の順に試します。
- S2 MK3 のヘッドホンは 3-4ch です。Phones ch を「Auto」か「3-4」にしてください。それ以外の機材は 1-2 / 3-4 を切り替えて確認します。
- スピーカー1組しかないときは、Monitor を Output と同じデバイスにすると、キュー音がマスターにミックスされます（§3-3）。
- 出力デバイスの実チャンネル数が4未満で、メイン・ヘッドホンを別チャンネルに出せない場合は、収まらない側（通常はヘッドホン側）への書き込みをスキップします。
  その場合は別デバイスを Monitor に指定してください。
- モニターのデバイスが開けなくても、メイン出力の再生は続きます。

**音が途切れる（プチプチ）**
Audio buffer を **Auto** にしてください。音切れが続くと自動で一段大きいサイズに切り替わります。固定している場合は大きくします。
Windows ではデバイスの **WASAPI** 版を選ぶと安定することがあります。

**コントローラーが反応しない**
- Traktor など他のDJソフトがコントローラーを使っていないか確認する。
- Settings › Devices で「Use」になっているか確認する。2台までなので、すでに2台つながっていると「Waiting」と出る。
- Controller Setup 左上の受信メッセージ数が0のままなら、USBの抜き差しをする。
- 割り当てがずれる場合は、Controller Setup でキャリブレーションし直す（Reset to default で初期値に戻せる）。
- Python から実行していて MIDI が使えないときは、`python-rtmidi` が入っていない可能性があります（§2-2）。

**m4a の曲がライブラリに出ない**
`ffmpeg` が PATH に無いと、AAC(m4a) / ALAC は非表示になります（§2-3）。ffmpeg を入れて、アプリを再起動してください。

**アップデートが提示されない**
Settings › Appearance › Updates で確認がオフになっていないか、「Skip this version」にしていないか（Help › Check for updates… なら表示されます）を
確認してください。「確認の上限に達しました」と出た場合は、GitHub の回数制限です。表示された時刻以降にもう一度お試しください。

**毎回「新しい版があります」と出る**
その版の `__version__`（`src/moum_deck/__init__.py`）が、リリースの版番号と違っています。パッケージ化の前に
`venv\Scripts\python -m moum_deck.release_check <リリースの版>` で確認してください（§7-4）。

**アップデートしたのにバージョンが変わらない**
次の起動時に「アップデートが完了しませんでした」と出た場合は、インストールが中断されています（管理者権限の確認で「いいえ」を押した等）。
Help › Check for updates… からやり直すか、リリースのページからインストーラーを実行してください。インストールの記録は
一時フォルダ（`%TEMP%\moum_deck_update_*\*.log`）に残ります。

---

## 6. macOS の状況

`mac` ブランチで macOS 対応を進めています（配布ビルドはまだありません。ソースから実行します）。

- 対象: macOS 12 以降（Intel / Apple Silicon）。macOS 12.7 / Intel で、起動・終了、Core Audio 出力の列挙と選択、
  S2 MK3 の認識・オープン・LED 出力までを確認済みです。Apple Silicon は未確認です。
- 起動: Python 3.12 を python.org から入れ、`run_moum_deck.command` をダブルクリックします
  （初回だけ venv の作成と依存のインストールを行います）。Apple 付属の古い `/usr/bin/python3` は使いません。
- PySide6: 6.11 系は macOS 13 以上専用のため、`requirements.txt` で **macOS だけ 6.9.3** を入れます（Windows は 6.11.2 のまま）。
- HID（S2 MK3）: macOS 用 hidapi 0.15.0（universal2、macOS 12 以上）を `src/moum_deck/controllers/vendor/hidapi/macos/` に同梱し、
  起動時に自動で読み込みます。追加のインストールは不要です。
- S2 MK3 は Mac では MIDI ポートとしても見えますが、初期設定では MIDI 側は使わない（Devices で Ignore）ため、二重に割り当てられません。
- 「入力監視」: `.command` から起動した場合、許可の対象は moum deck ではなく **ターミナル** です。
  macOS 12 では「システム環境設定 › セキュリティとプライバシー › プライバシー › 入力監視」、13 以降は
  「システム設定 › プライバシーとセキュリティ › 入力監視」。S2 MK3 で本当に必要かは実機確認中です（★VERIFY）。
- USB メモリ: `/Volumes` 配下のうち、外付けの物理ドライブだけを USB として扱います（.dmg のディスクイメージ、ネットワーク共有、内蔵ボリュームは対象外）。
- キーボードショートカット: 画面の案内の「Ctrl+L」などは、Mac では「⌘L」と表示され、⌘ キーで操作します。
- m4a / ALAC には Windows と同じく `ffmpeg` が必要です（Homebrew 等で入れて PATH に追加）。
- .app / .dmg は GitHub Actions で作成します（バージョンのタグを push すると、Intel 用と Apple Silicon 用の .dmg）。
  タグのリリースがまだ無いときは**下書き（draft）**として作り、.dmg を添付します。アプリの更新確認は下書きを見ないので、
  同じタグで Windows のインストーラーも同じ下書きに付きます（§7-4）。リリースノートを足してから、GitHub で手動で公開してください。アプリ内アップデートは、Mac では .dmg を開くところまでです（入れ替えは手動）。
- 署名は簡易署名（ad-hoc）のみで、Apple の Developer ID 署名と公証はしていません。ダウンロードした .app は Gatekeeper に止められるので、
  初回は システム設定 › プライバシーとセキュリティ の「このまま開く」、または `xattr -dr com.apple.quarantine "/Applications/moum deck.app"` で開きます
  （macOS 15 以降は右クリック →「開く」が使えません）。表示をなくすには Apple Developer Program の登録と、ビルドへの署名・公証の組み込みが必要です。

### 6-1. Mac での確認用スクリプト

```
venv/bin/python tools/mac_controller_check.py                 # コントローラー・MIDI・音声出力の確認（音は出しません）
venv/bin/python tools/mac_controller_check.py --interactive   # さらに30秒間、触った操作を表示
venv/bin/python tools/mac_smoke_launch.py                     # アプリを画面なしで起動→出力を選択→終了（音は出しません）
```

テストを音を出さずに流すには:

```
PYTHONPATH=tests QT_QPA_PLATFORM=offscreen venv/bin/python -m pytest -p silent_audio_plugin
```

### 6-2. macOS の ★VERIFY 残件

| 箇所 | 確認内容 |
|---|---|
| `ui/mac_permissions.py` | S2 MK3 のボタン・ジョグ入力の受信に「入力監視」の許可が要るか |
| `controllers/hid_driver.py`（同梱 hidapi） | Apple Silicon で読み込めるか。ダウンロード（隔離属性付き）で配った場合に Gatekeeper に止められないか |
| `audio/engine.py` の出力チャンネル配置 | S2 MK3（4ch）で 1/2 がマスター、3/4 がヘッドホンになるか（Mac での実音確認） |
| USB メモリ検出 | 実際の USB メモリ・SD カードが認識され、ディスクイメージは無視されるか |

## 7. 開発者向け

### 7-1. プロジェクト構成

| 場所 | 内容 |
|---|---|
| `src/moum_deck/main.py` | エントリポイント（`python -m moum_deck.main`） |
| `src/moum_deck/audio/` | オーディオエンジン、デッキ、DSP、エフェクト、タイムストレッチ、BPM/キー解析、デコード、録音、Auto buffer |
| `src/moum_deck/controllers/` | コントローラー層（MIDI / HID ドライバー、マッピング、キャリブレーション、S2 MK3、セッション） |
| `src/moum_deck/library/` | ライブラリDB、スキャン、タグ、iTunes取り込み、USB検出、エクスポート、ソース管理 |
| `src/moum_deck/ui/` | 画面（メイン、デッキ、ミキサー、ライブラリ、設定、Controller Setup、セットアップガイド、更新ダイアログ、i18n、テーマ） |
| `src/moum_deck/updater.py`, `config.py`, `pad_colors.py` | アップデート確認、設定（`settings.json`）、パッドの色 |
| `tests/` | テスト（pytest。ハードウェア不要） |
| `docs/` | 案件ドキュメント（§7-5） |

### 7-2. テストの実行

ハードウェア（コントローラー・USBメモリ・オーディオ機材）なしで実行できます。

```
venv\Scripts\activate
pytest tests -v
```

`tests/conftest.py` が `QT_QPA_PLATFORM=offscreen` を設定し、テストごとにアプリデータを一時フォルダへ隔離します。
ffmpeg が無い環境では、ffmpeg 経路のテストだけスキップされます。

実機確認用の診断ツール（ハードウェアが必要）：

```
python -m moum_deck.controllers.midi_monitor    # 生のMIDIメッセージを表示
python -m moum_deck.controllers.hid_monitor     # 生のHIDレポートを表示
```

### 7-3. アプリデータの場所と上書き

設定（`settings.json`）・ライブラリDB・解析キャッシュは、OS標準のユーザーデータ領域の `moum_deck` フォルダに保存されます
（Windows: `%APPDATA%\moum_deck\`、macOS: `~/Library/Application Support/moum_deck/`）。

環境変数 **`MOUM_DECK_APP_DATA_DIR`** にフォルダを指定すると、保存先をそのフォルダに完全に切り替えられます。
手作業の確認スクリプトなどでは、実データ（ライブラリやプレイリスト）を壊さないよう、必ずこれを一時フォルダに向けてください。
pytest 経由のテストでは自動で隔離されます。

ローカルのライブラリDB（`local_library.db`）だけは `journal_mode=WAL`（ロック待ち 5 秒）で開きます。USB ドライブの
`.moum_deck/library.db` とネットワーク上のDBは従来どおりのジャーナル方式です。WAL にできない（読み取り専用など）ときは、
そのままの方式で動きます。終了時に `PRAGMA wal_checkpoint(TRUNCATE)` を行います。WAL は DB ファイルに残る設定で、
戻すには moum deck を終了してから `PRAGMA journal_mode=DELETE` を実行します（ただしこの版の moum deck は起動のたびに WAL にします）。
ほかのプロセス（moum player など）がこのDBにコミットすると、`PRAGMA data_version` の定期確認（3 秒ごと）で検知し、
操作の邪魔にならないとき（ドラッグ・メニュー・ダイアログ・スキャン・曲のロード中などではないとき）に一覧・プレイリスト・サイドバーを読み直します。

### 7-4. パッケージ化のメモ

Windows のインストーラー（`moum_deck-<版>-Setup.exe`）は GitHub Actions（`.github/workflows/build-windows.yml`）で作ります。
バージョンのタグ（`v1.2.3`）を push すると、Inno Setup と同梱の Python（python.org の embeddable 版）でインストーラーを作り、
mac と同じ下書きのリリースに添付します。手元の Windows でも `python packaging/windows/build_installer.py` で作れます
（`__version__` と同じ X.Y の Python と Inno Setup 6 が必要）。

- アプリ名・AppId・インストール先・アイコン・Python の版などは `packaging/windows/installer.toml` だけにまとめています。
  **AppId は変えないでください**（変えると上書き更新にならず、2 つ目のアプリとして入ります）。
- インストール後の構成：`<インストール先>\python\pythonw.exe`（同梱 Python と依存パッケージ）と `<インストール先>\app\moum_deck\`（本体）。
  ショートカットは `pythonw.exe -m moum_deck.main` を起動します。更新のたびに `python` と `app` のフォルダは丸ごと入れ替わります（設定やライブラリは `%APPDATA%` 側なので消えません）。

配布ビルドを作るときは、次にも注意してください。

- **`ui/fonts` と `ui/splash` のフォルダ全体を同梱する**（パッケージデータとして）。fonts が無いとOS標準の書体で表示され、
  splash が無いと仮の画面が出ます。splash の使い方は `src/moum_deck/ui/splash/README.txt` を参照。
- **`ui/icons` も同梱し、exe とインストーラーのアイコンに `src/moum_deck/ui/icons/moum_deck.ico` を指定する**
  （ウィンドウ・タスクバーのアイコンはアプリが `ui/icons` から設定します）。アイコンを変えるときは
  `moum_icon.svg` を差し替え、同じ名前で PNG と .ico を作り直してください
  （`python tools/render_app_icon.py` で一括して作り直せます）。
- **`controllers/vendor/` も同梱する**（Windows 用 `hidapi.dll` と各 `THIRD_PARTY_NOTICE`。ライセンス表記を配布物に含める）。
- **アップデートの確認先**は `src/moum_deck/updater.py` の `UPDATE_REPO`（`mome0311/moum_deck`）。ソースから実行するときだけ、
  環境変数 `MOUM_DECK_UPDATE_REPO` で上書きできます（配布ビルドでは無視）。
- **同梱 Python で配布する場合（上記の CI、以前の mome_packager も同じ形）**：ショートカットが同梱の `pythonw.exe` で moum deck を直接起動します（仲介のランチャーはありません）。
  リリースに添付するのは `moum_deck-<版>-Setup.exe`（Inno Setup）だけです。
- **アプリ内アップデート（Windows）**：moum deck が Setup.exe をダウンロード・照合し、moum deck の終了を待ってから
  `/SILENT /SUPPRESSMSGBOXES /NORESTART /SP-` で実行します（ウィザードなし・進捗のみ）。`/SILENT` のインストーラーが moum deck を
  起動し直すので、moum deck 側からは起動しません（PyInstaller などの exe 単体の配布（`sys.frozen`）の場合だけ、moum deck が起動し直します）。
- **バージョンは `src/moum_deck/__init__.py` の `__version__`** で、スプラッシュ・About・アップデート比較に使われます。リリースのタグは `v1.4.0` / `1.4.0` のどちらでも比較できます。
  **パッケージ化で入力する版と必ず同じにしてください**（違うと、毎回「新しい版があります」と出ます）。パッケージ化の前に
  `venv\Scripts\python -m moum_deck.release_check 2.0.0`（入力する版）を実行するか、`MOUM_DECK_RELEASE_VERSION=2.0.0` を設定してテストを実行すると、
  食い違いがあれば失敗します（`tests/test_release_version.py`）。
- **リリースに付けるインストーラーの名前**：Windows は `.exe` か `.msi`（名前に `setup` / `installer` / `win` を含むものを優先、`portable` は後回し）、
  macOS は `.dmg` > `.pkg` > `.zip`。該当が無いと「Update now」はリリースのページを開くだけです。GitHub が sha256 digest を返す添付ファイルだけ自動インストールされます。
- 依存パッケージは `requirements.txt` で版を固定しています（開発機の環境に合わせた版）。

### 7-5. 設計判断

- 設計の制約・外部との契約・検討して却下した案は [`docs/PJ_moum_deck_04_ARCHITECTURE.md`](docs/PJ_moum_deck_04_ARCHITECTURE.md)。
- 決定ログ（DEC-xx）、実機検証の状況、学びは [`docs/PJ_moum_deck_00_STATE.md`](docs/PJ_moum_deck_00_STATE.md)。
- 要件の出どころは [`docs/PJ_moum_deck_01_BRIEF.md`](docs/PJ_moum_deck_01_BRIEF.md)。

要点だけ挙げます（詳細は上記を参照）。

- Python + PySide6。DSPは numpy / scipy のベクトル化演算で書き、オーディオコールバックの重い処理を避ける。
- キーロックのタイムストレッチ、BPM/キー解析は自前実装（GPL系ライブラリを避けるため）。
- ライブラリはSQLite（USBメモリでの可搬性）。録音はキュー＋別スレッドでファイル書き込み。
- コントローラー層は機種非依存：MIDI は `MidiMapping`、HID は `HidMapping` というデータで操作との対応を持ち、
  S2 MK3 は工場出荷の `HidMapping` と LED 出力を持つドライバー、DDJ-400 / DDJ-FLX4 は組み込みの `MidiMapping`（LED・14bit・パッドモード追従つき）を持つ。ユーザーの設定が優先される。
- コントローラーやUSB監視のスレッドからは、Qt のシグナル経由でUIスレッドへ橋渡しする。

---

## 8. ライセンスとクレジット

### プロジェクトのライセンス

**未定**です（ライセンスを決めたら、ここに書いて `LICENSE` ファイルを置きます）。

### サードパーティ

| 対象 | 内容 | 詳細 |
|---|---|---|
| S2 MK3 のHIDレポート形式 | [sauri1/mixxx-traktor-s2-mk3-hid](https://github.com/sauri1/mixxx-traktor-s2-mk3-hid)（MIT License, Copyright (c) 2019 Antti Puranen）のスクリプトから、入力のバイト位置・ビット・値の範囲と、LED出力のバイト位置・値を参照しました。コードは複製せず、数値（ハードウェアの事実）だけを読み取って独自に再構成しています | `src/moum_deck/controllers/vendor/mixxx_s2mk3/THIRD_PARTY_NOTICE.txt`（MIT全文あり） |
| hidapi | Windows 用 `hidapi.dll` を同梱（hidapi 0.15.0、BSD-3-Clause） | `src/moum_deck/controllers/vendor/hidapi/THIRD_PARTY_NOTICE.txt` |
| Inter Tight フォント | `ui/fonts/` に同梱（SIL Open Font License 1.1、Copyright 2022 The Inter Project Authors） | `src/moum_deck/ui/fonts/OFL.txt`、`THIRD_PARTY_NOTICE.md` |
| 使用ライブラリ | PySide6（Qt for Python）、sounddevice（PortAudio）、soundfile（libsndfile）、numpy、scipy、mutagen、mido、python-rtmidi、hid、psutil | `requirements.txt`。各ライブラリのライセンスに従います |

DDJ-400 / DDJ-FLX4 の組み込みマッピングの数値は、AlphaTheta（Pioneer DJ）公開の MIDI メッセージリストに基づきます。

- [DDJ-400 List of MIDI messages（version 1.00）](https://downloads.support.alphatheta.com/software_info/dj-controllers/DDJ-400/DDJ-400_MIDI_Message_List_E1.pdf)
- [DDJ-FLX4 MIDI Message List](https://www.pioneerdj.com/-/media/pioneerdj/software-info/controller/ddj-flx4/ddj-flx4_midi_message_list_j1.pdf)（作業時は取得できなかったため、DDJ-400 のリストと下記で照合）
- 照合に使用：[Mixxx の DDJ-FLX4 マッピング](https://github.com/mixxxdj/mixxx/blob/main/res/controllers/Pioneer-DDJ-FLX4.midi.xml)（Mixxx プロジェクト、GPL-2.0-or-later）。番号（ハードウェアの事実）だけを照合し、コードは複製していません。DDJ-FLX4 の初期化 SysEx のバイト列も同スクリプトの記載によります。

実機での確認は未実施です（§4-12）。

### 商標

Traktor は Native Instruments GmbH、DDJ-400・DDJ-FLX4 と rekordbox は AlphaTheta Corporation の商標です。
moum deck は、これらの企業とは関係のない独立したソフトウェアです。
