"""Japanese strings: Settings, Controller Setup, setup guide (onboarding).

Hardware labels (CUE, PLAY, SYNC, KEY LOCK, LOOP, FX, ...) and the names of the controls drawn
in the Controller Setup diagram are not here on purpose: they stay English, as printed on the
hardware."""

JA_SETTINGS = {
    "Audio & controllers": "オーディオ / コントローラー",
    "Appearance": "外観",
    "Done": "完了",
    "Master output": "マスター出力",
    "One controller plays the mix": "ミックスは1台のコントローラーから出力",
    "All decks are mixed together and played from one controller's main output. Pick the audio device for each controller; the monitor/cue device is optional (use it when the main device has no spare channels for headphones).":
        "すべてのデッキをミックスし、1台のコントローラーのメイン出力から再生します。コントローラーごとにオーディオデバイスを選んでください。モニター/キューデバイスは任意です (メインデバイスにヘッドホン用の空きチャンネルがない場合に使います)。",
    "No controllers connected.": "コントローラーが接続されていません。",
    "Main out": "メイン出力",
    "Main out · not connected": "メイン出力 · 未接続",
    "(output device not selected)": "(出力デバイス未選択)",
    "(monitor: same as output device)": "(モニター: 出力デバイスと同じ)",
    "Auto": "自動",
    "Monitor output channels. Auto = 3-4 on 4-channel devices (where DJ controllers put the headphone jack), otherwise 1-2.":
        "モニター出力チャンネル。自動 = 4チャンネルのデバイスでは3-4 (DJコントローラーのヘッドホン端子がある位置)、それ以外は1-2。",
    "Output": "出力",
    "Monitor": "モニター",
    "Phones ch": "ヘッドホンch",
    "any": "指定なし",
    "{name} ({api}) - not found": "{name} ({api}) - 見つかりません",
    "Audio buffer": "オーディオバッファー",
    "Auto picks a size for your audio device and raises it by itself if dropouts occur. Smaller fixed buffers respond to the jog and faders sooner.":
        "自動はオーディオデバイスに合わせてサイズを選び、音切れが起きると自動で大きくします。固定の小さいバッファーほど、ジョグやフェーダーへの反応が速くなります。",
    "samples": "サンプル",
    "Sample rate": "サンプルレート",
    "Changing the sample rate takes effect after a restart.": "サンプルレートの変更は再起動後に反映されます。",
    "{ms} ms": "{ms} ms",
    "Controllers and decks": "コントローラーとデッキ",
    "CONTROLLER": "コントローラー",
    "TYPE": "種類",
    "STATUS": "状態",
    "DECKS": "デッキ",
    "HEADPHONES": "ヘッドホン",
    "Connected": "接続中",
    "Own phones out · monitors {letters}": "専用ヘッドホン出力 · {letters}をモニター",
    "Identify": "識別",
    "Calibrate…": "キャリブレーション…",
    "No controllers connected. Plug one in - it is detected automatically.":
        "コントローラーが接続されていません。接続すると自動的に検出されます。",
    "If a controller is unplugged, its decks keep playing and it reconnects automatically when plugged back in.":
        "コントローラーを抜いてもデッキは再生を続け、再び接続すると自動的に復帰します。",
    "Controller Setup…": "Controller Setup…",
    "Deck layout": "デッキレイアウト",
    "Also switchable from the header of the main screen.": "メイン画面のヘッダーからも切り替えられます。",
    "macOS permissions": "macOSの権限",
    "Check in System Settings": "システム設定で確認",
    "Not needed on this OS": "このOSでは不要",
    "Input Monitoring": "入力監視",
    "System Settings › Privacy & Security › Input Monitoring › moum deck":
        "システム設定 › プライバシーとセキュリティ › 入力監視 › moum deck",
    "Check in System Preferences": "システム環境設定で確認",
    "System Preferences › Security & Privacy › Privacy › Input Monitoring › moum deck":
        "システム環境設定 › セキュリティとプライバシー › プライバシー › 入力監視 › moum deck",
    "System Settings › Privacy & Security › Input Monitoring › Terminal (the app moum deck was started from)":
        "システム設定 › プライバシーとセキュリティ › 入力監視 › ターミナル（moum deck を起動したアプリ）",
    "System Preferences › Security & Privacy › Privacy › Input Monitoring › Terminal (the app moum deck was started from)":
        "システム環境設定 › セキュリティとプライバシー › プライバシー › 入力監視 › ターミナル（moum deck を起動したアプリ）",
    "macOS: if a HID controller (S2 MK3) does not respond, allow moum deck in System Preferences › Security & Privacy › Privacy › Input Monitoring, then restart the app.":
        "macOS: HIDコントローラー (S2 MK3) が反応しない場合は、システム環境設定 › セキュリティとプライバシー › プライバシー › 入力監視 で moum deck を許可してから、アプリを再起動してください。",
    "macOS: if a HID controller (S2 MK3) does not respond, allow Terminal (the app moum deck was started from) in System Settings › Privacy & Security › Input Monitoring, then quit Terminal and start moum deck again.":
        "macOS: HIDコントローラー (S2 MK3) が反応しない場合は、システム設定 › プライバシーとセキュリティ › 入力監視 でターミナル（moum deck を起動したアプリ）を許可し、ターミナルを終了してから moum deck をもう一度起動してください。",
    "macOS: if a HID controller (S2 MK3) does not respond, allow Terminal (the app moum deck was started from) in System Preferences › Security & Privacy › Privacy › Input Monitoring, then quit Terminal and start moum deck again.":
        "macOS: HIDコントローラー (S2 MK3) が反応しない場合は、システム環境設定 › セキュリティとプライバシー › プライバシー › 入力監視 でターミナル（moum deck を起動したアプリ）を許可し、ターミナルを終了してから moum deck をもう一度起動してください。",
    "Devices": "デバイス",
    "Which connected devices moum deck uses as controllers": "コントローラーとして使う接続デバイス",
    "No MIDI or HID controller devices found.": "MIDI / HID コントローラーデバイスが見つかりません。",
    "DEVICE": "デバイス",
    "USE": "使用",
    "Use": "使う",
    "Ignore": "無視",
    "Waiting - both deck pairs are taken by other controllers": "待機中 - 2組のデッキは他のコントローラーが使用中です",
    "Unknown MIDI ports (e.g. an audio interface's MIDI port) are ignored until you choose Use. Switch a new MIDI controller on here, then map it in Controller Setup.":
        "不明なMIDIポート (オーディオインターフェースのMIDIポートなど) は、「Use」を選ぶまで無視されます。新しいMIDIコントローラーはここでオンにしてから、Controller Setup で割り当ててください。",
    # ---- library ----
    "Where your music comes from": "音楽の取り込み元",
    "Folders are scanned incrementally: only new or changed files are re-read. USB drives are picked up automatically when plugged in. Removing a source only takes its tracks out of moum deck - your music files are never touched.":
        "フォルダーは差分スキャンされ、新しいファイルや変更されたファイルだけが読み直されます。USBドライブは接続すると自動的に認識されます。ソースを削除しても、moum deck からトラックが消えるだけで、音楽ファイルには一切触れません。",
    "{n} track in the library": "ライブラリ: {n}曲",
    "{n} tracks in the library": "ライブラリ: {n}曲",
    "No folders or libraries added yet. Add a folder or import your iTunes / Music library below.":
        "フォルダーやライブラリがまだ追加されていません。下のボタンからフォルダーを追加するか、iTunes / Music ライブラリを読み込んでください。",
    "USB drives": "USBドライブ",
    "+ Add folder…": "+ フォルダーを追加…",
    "Import iTunes / Music library…": "iTunes / Music ライブラリを読み込み…",
    "Folder": "フォルダー",
    "iTunes / Music": "iTunes / Music",
    "iTunes / Music library (imported earlier)": "iTunes / Music ライブラリ (以前に読み込み済み)",
    "Last scanned {when}": "最終スキャン {when}",
    "Last scanned: unknown": "最終スキャン: 不明",
    "not found right now": "現在見つかりません",
    "Rescan": "再スキャン",
    "Re-import": "再読み込み",
    "Read this folder again for new or changed files": "このフォルダーを再度スキャンして、新規・変更ファイルを取り込みます",
    "Import this library file again": "このライブラリファイルをもう一度読み込みます",
    "Stop loading this source and remove its tracks from moum deck (your music files are not touched)":
        "このソースの読み込みをやめ、moum deck からそのトラックを削除します (音楽ファイルには触れません)",
    "{count} · stored on the drive itself; unplug it to stop loading it":
        "{count} · ドライブ自体に保存されています。読み込みをやめるには取り外してください",
    "Cancel": "キャンセル",
    # ---- analysis / appearance ----
    "Analysis": "解析",
    "BPM, key, beat grid, waveform": "BPM、キー、ビートグリッド、波形",
    "Tracks are analysed the first time they are loaded onto a deck, in the background, and the results are cached in the library - a track is never analysed twice. Beat grids can be nudged per track with GRID on the deck.":
        "トラックは、初めてデッキにロードしたときにバックグラウンドで解析され、結果はライブラリに保存されます - 同じトラックを2度解析することはありません。ビートグリッドは、デッキのグリッドでトラックごとに微調整できます。",
    "Light for daytime, dark for the club": "昼はライト、クラブではダーク",
    "Dark mode uses a warm charcoal ground and soft cream text so the screen does not glare in a dim room. It switches immediately and is remembered. Also available from Workspace > Dark mode (Ctrl+Shift+D).":
        "ダークモードは、暖かみのあるチャコールの地と柔らかいクリーム色の文字で、暗い場所でも画面がまぶしくなりません。すぐに切り替わり、設定は保存されます。Workspace > Dark mode (Ctrl+Shift+D) からも切り替えられます。",
    # ---- pad colours ----
    "Pad colours": "パッドの色",
    "One colour per pad mode": "パッドモードごとに1色",
    "The pads on screen and on the controllers light in the colour of their mode. A controller shows the nearest colour its pads can make. Changes apply at once.":
        "画面上とコントローラー上のパッドは、モードごとの色で光ります。コントローラーは、パッドで出せる最も近い色で表示します。変更はすぐに反映されます。",
    "Choose…": "選択…",
    "One colour": "1色",
    "Per cue": "キューごと",
    "Hot cue colours": "ホットキューの色",
    "Reset to defaults": "既定に戻す",
    "Pad colour": "パッドの色",
    "Light": "ライト",
    "Dark": "ダーク",
    "Interface language. The main window changes immediately; windows that are already open update the next time you open them.":
        "表示言語。メインウィンドウはすぐに切り替わり、すでに開いているウィンドウは次に開いたときに反映されます。",
    "Interface size. Make it smaller when the window does not fit the screen, larger to read it from further away. It takes effect the next time moum deck starts.":
        "画面全体の表示サイズです。ウィンドウが画面に収まらないときは小さく、離れて見るときは大きくしてください。次に moum deck を起動したときに反映されます。",
    "Restart moum deck to apply.": "反映するには moum deck を再起動してください。",
}

JA_SETUP_DIALOG = {
    "byte {n}": "バイト{n}",
    "bytes {a}-{b}": "バイト{a}-{b}",
    "Detected {where} - turn it a bit more, then Capture": "{where}を検出 - もう少し回してから「Capture」を押してください",
    "Detected {where} - move it end to end, then Capture": "{where}を検出 - 端から端まで動かしてから「Capture」を押してください",
    "Controller Setup": "Controller Setup",
    "Register HID device…": "HIDデバイスを登録…",
    "No controller": "未接続",
    "Connect one, or register a HID device": "コントローラーを接続するか、HIDデバイスを登録してください",
    "Measure idle": "アイドル値を測定",
    "Buttons and pads have no range to calibrate; selecting one runs a press test.":
        "ボタンとパッドにはキャリブレーションする範囲がありません。選ぶと押下テストを実行します。",
    "Select a control": "コントロールを選択",
    "Click it on the diagram": "図の上でクリックしてください",
    "raw": "生値",
    "Start calibration": "キャリブレーション開始",
    "Reset to default": "初期値に戻す",
    "Calibration is stored per controller on this computer and applied whenever the controller connects. Reset returns the control to the factory range.":
        "キャリブレーションはコントローラーごとにこのコンピューターへ保存され、接続のたびに適用されます。リセットすると工場出荷時の範囲に戻ります。",
    "STEPS": "手順",
    "OPTIONS": "オプション",
    "Not mapped yet": "まだ割り当てなし",
    'Reset "{name}" to default': "「{name}」を初期値に戻す",
    "Hands off the controller…\nmeasuring its idle state": "コントローラーに触れないでください…\nアイドル状態を測定中",
    "DECK {letter} · {owner}": "デッキ {letter} · {owner}",
    "{n} messages received": "{n}件のメッセージを受信",
    "Calibrated": "キャリブレーション済み",
    "Not calibrated": "未キャリブレーション",
    "Selected": "選択中",
    "{name}  (interface {n})": "{name}  (インターフェース {n})",
    "all controller slots may be in use": "すべてのコントローラー枠が使用中の可能性があります",
    "Click a control to calibrate it": "キャリブレーションするコントロールをクリックしてください",
    "No input yet - move the control on the controller, then capture.":
        "まだ入力がありません - コントローラーのコントロールを動かしてから、キャプチャしてください。",
    "The knob did not send anything - turn it a few clicks and capture again.":
        "ノブから何も送られてきません - 数クリック回してから、もう一度キャプチャしてください。",
    "Connect a controller\n(or register a HID device above)": "コントローラーを接続してください\n(または上でHIDデバイスを登録)",
    "{done} of {total} controls calibrated": "{total}個中{done}個のコントロールをキャリブレーション済み",
    "MIXER · CHANNEL {letter} · {owner}": "ミキサー · チャンネル {letter} · {owner}",
    "MIXER · {owner}": "ミキサー · {owner}",
    "Counting ticks": "ティックをカウント中",
    "ticks": "ティック",
    "⚠ read error: {err}": "⚠ 読み取りエラー: {err}",
    "LIVE INPUT": "ライブ入力",
    "Close other DJ software that might be using it, then try again.":
        "このデバイスを使っている可能性のある他のDJソフトを閉じてから、もう一度お試しください。",
    "Nothing has moved yet - move the control through its whole range, then capture again.":
        "まだ何も動いていません - コントロールを全範囲動かしてから、もう一度キャプチャしてください。",
    "No push detected - skipped (the knob may not be a button).":
        "押し込みを検出できませんでした - スキップします (このノブはボタンではない可能性があります)。",
    "No touch sensor detected - skipped. Turn the jog in the next step.":
        "タッチセンサーを検出できませんでした - スキップします。次の手順でジョグを回してください。",
    "Raw {lo}–{hi} · {bits}-bit": "生値 {lo}–{hi} · {bits}ビット",
    "{v} ticks": "{v} ティック",
    "Listening…": "待機中…",
    "Start press test": "押下テスト開始",
    "Detecting the control… {hint}": "コントロールを検出中… {hint}",
    "⚠ no data yet - press any button; if still nothing, replug it and close other DJ software":
        "⚠ まだデータがありません - 何かボタンを押してください。それでも変わらない場合は、接続し直して他のDJソフトを閉じてください",
    "Unknown HID device": "不明なHIDデバイス",
    "Registered, but the device could not be opened:\n{reason}": "登録しましたが、デバイスを開けませんでした:\n{reason}",
    "The jog did not send anything - turn it one full revolution and capture again.":
        "ジョグから何も送られてきません - ちょうど1回転させてから、もう一度キャプチャしてください。",
    "Recalibrate": "再キャリブレーション",
    "Capture": "キャプチャ",
    "Save calibration": "キャリブレーションを保存",
    "Press and release the control on the controller.": "コントローラーのコントロールを押して離してください。",
    "Do the highlighted step, then press Capture.": "ハイライトされた手順を行ってから、キャプチャを押してください。",
    "All steps captured. Save to apply the calibration.": "すべての手順をキャプチャしました。保存するとキャリブレーションが適用されます。",
    "Calibration saved.": "キャリブレーションを保存しました。",
    # kind captions
    "Fader · absolute": "フェーダー · 絶対値",
    "Knob · absolute": "ノブ · 絶対値",
    "Jog · relative + touch": "ジョグ · 相対値 + タッチ",
    "Encoder · turn + push": "エンコーダー · 回転 + 押し込み",
    "Button · momentary": "ボタン · モーメンタリー",
    # states
    "Calibrating…": "キャリブレーション中…",
    "Ready to save": "保存できます",
    "Mapped": "割り当て済み",
    "Not mapped": "未割り当て",
    "Testing…": "テスト中…",
    "Press test passed": "押下テスト合格",
    "Not tested": "未テスト",
    # calibration steps / options (controllers/calibration.py)
    "Move the fader all the way down": "フェーダーを一番下まで下げる",
    "Hold it at the bottom until the value settles.": "値が落ち着くまで下で止めておく。",
    "Turn fully left": "左いっぱいに回す",
    "Hold it against the end stop.": "端に当たるまで回したままにする。",
    "Move it all the way up": "一番上まで上げる",
    "Push firmly to the end stop.": "端まで確実に押し上げる。",
    "Turn fully right": "右いっぱいに回す",
    "Set it to the centre click": "センタークリックに合わせる",
    "Let it rest in the centre detent.": "センターのクリック位置で止める。",
    "Set to the centre click": "センタークリックに合わせる",
    "Leave the jog untouched": "ジョグに触れない",
    "Keep your hands off the platter.": "プラッターから手を離しておく。",
    "Rest your hand on the top plate": "トッププレートに手を置く",
    "Touch the top without turning it.": "回さずに上面に触れる。",
    "Turn one full revolution clockwise": "時計回りにちょうど1回転させる",
    "Use the registration mark; ticks are counted.": "目印を基準にします。ティック数をカウントします。",
    "Press and release the control": "コントロールを押して離す",
    "Any press is enough.": "1回押せば十分です。",
    "Turn it a few clicks clockwise": "時計回りに数クリック回す",
    "Slowly, one click at a time.": "ゆっくり、1クリックずつ。",
    "Dead zone at ends": "両端のデッドゾーン",
    "Direction": "方向",
    "Centre detent": "センターのクリック",
    "Sensitivity": "感度",
    "LED test": "LEDテスト",
    "Normal": "通常",
    "Reversed": "反転",
    "Off": "オフ",
    "On": "オン",
    "Low": "低",
    "High": "高",
    # calibration errors
    "Both end points are needed.": "両端の値が必要です。",
    "The two end points are too close ({lo} and {hi}). Move the control all the way to each end and capture again.":
        "両端の値が近すぎます ({lo} と {hi})。コントロールを両端までいっぱいに動かして、もう一度キャプチャしてください。",
    "Minimum and maximum are the same value - the control did not move.": "最小値と最大値が同じです - コントロールが動いていません。",
    "The centre value is outside the captured range - capture it again.": "センター値がキャプチャした範囲の外にあります - もう一度キャプチャしてください。",
    "Too few ticks counted - turn one full revolution and capture again.": "ティック数が少なすぎます - ちょうど1回転させて、もう一度キャプチャしてください。",
}

JA_ONBOARDING = {
    "Setup guide": "セットアップガイド",
    "Skip setup": "セットアップをスキップ",
    "Close": "閉じる",
    "Back": "戻る",
    "Next": "次へ",
    "Finish": "完了",
    "Step {n} of {total} · {name}": "ステップ {n}/{total} · {name}",
    "Welcome": "ようこそ",
    "Controller": "コントローラー",
    "Audio output": "オーディオ出力",
    "Mapping": "マッピング",
    "Library": "ライブラリ",
    "Done": "完了",
    "Welcome to moum deck": "moum deck へようこそ",
    "Let's get your controller ready": "コントローラーを準備しましょう",
    "moum deck is a DJ app for your own music library, played with a MIDI or HID DJ controller - or just the keyboard and mouse. This short guide sets up the essentials: which controller to use, where the sound comes out (speakers and headphones), how to map a controller that is not supported out of the box, and where your music lives.":
        "moum deck は、手持ちの音楽ライブラリをMIDI / HID DJコントローラー (またはキーボードとマウスだけ) で再生するDJアプリです。この短いガイドでは、使うコントローラー、音の出力先 (スピーカーとヘッドホン)、標準対応でないコントローラーの割り当て方、音楽の置き場所といった基本を設定します。",
    "Every step is optional. You can skip now and come back any time from Help > Setup guide…":
        "どのステップも任意です。今はスキップして、あとから Help > Setup guide… でいつでも戻れます。",
    "Connect your controller": "コントローラーを接続",
    "Plug it in - it shows up here": "接続するとここに表示されます",
    "The Traktor Kontrol S2 MK3, the Pioneer DDJ-400 and the Pioneer DDJ-FLX4 work out of the box. Any other controller needs to be mapped once (step 4). Audio interfaces often expose a MIDI port too: it is ignored unless you switch it to Use.":
        "Traktor Kontrol S2 MK3、Pioneer DDJ-400、Pioneer DDJ-FLX4 はそのまま使えます。それ以外のコントローラーは一度割り当てが必要です (ステップ4)。オーディオインターフェースもMIDIポートを持つことが多いですが、「Use」に切り替えない限り無視されます。",
    "macOS: if a HID controller (S2 MK3) does not respond, allow moum deck in System Settings › Privacy & Security › Input Monitoring, then restart the app.":
        "macOS: HIDコントローラー (S2 MK3) が反応しない場合は、システム設定 › プライバシーとセキュリティ › 入力監視 で moum deck を許可してから、アプリを再起動してください。",
    "No controller found yet": "コントローラーがまだ見つかりません",
    "Connect it with USB and switch it on. This list updates by itself.": "USBで接続して電源を入れてください。この一覧は自動で更新されます。",
    "Works out of the box": "そのまま使えます",
    "In use": "使用中",
    "Waiting for a free deck pair": "空いているデッキの組を待っています",
    "Ignored": "無視中",
    "Use": "使う",
    "Ignore": "無視",
    "Rescan": "再スキャン",
    "Speakers and headphones": "スピーカーとヘッドホン",
    "No controller is connected, so there is nothing to attach the output to yet. Go back to connect one - or skip this step and use Settings later. Until then the system default output is used.":
        "コントローラーが接続されていないため、出力を割り当てる先がまだありません。戻って接続するか、このステップをスキップして後で設定から行ってください。それまではシステム既定の出力を使います。",
    "Master output: where the mix is played. Pick the audio interface of your controller ({name}) for its main outputs, or any other device. Headphones: leave it on the controller's own phones jack, or choose another device (for example the laptop's headphone jack).":
        "マスター出力: ミックスを再生する場所です。コントローラー ({name}) のオーディオインターフェースのメイン出力か、ほかのデバイスを選んでください。ヘッドホン: コントローラー自身のヘッドホン端子のままにするか、別のデバイス (たとえばノートPCのヘッドホン端子) を選びます。",
    "System default output": "システム既定の出力",
    "Headphones: same device as the output (phones jack)": "ヘッドホン: 出力と同じデバイス (ヘッドホン端子)",
    "MASTER OUTPUT": "マスター出力",
    "for {name}": "{name}用",
    "HEADPHONES / MONITOR": "ヘッドホン / モニター",
    "Test sound": "テスト音",
    "Playing a short tone…": "短い音を再生中…",
    "Could not play: {exc}": "再生できません: {exc}",
    "Buffer size is Auto: it adapts to your device and grows by itself if the sound crackles.":
        "バッファーサイズは自動です。デバイスに合わせて選び、音が途切れるときは自動で大きくします。",
    " WASAPI is preferred on Windows.": " Windowsでは WASAPI を優先します。",
    "The {name} has a 4-channel audio interface: the master comes out of outputs 1/2 and the headphones out of 3/4, so leave Headphones on the same device. ": "{name} は4チャンネルのオーディオインターフェースを内蔵しています。マスターは出力 1/2、ヘッドホンは 3/4 から出るので、ヘッドホンは同じデバイスのままにしてください。",
    "Suggested: {name} ({api}), the controller's own interface. ": "おすすめ: {name} ({api}) - コントローラー自身のインターフェースです。",
    "Map and calibrate": "割り当てとキャリブレーション",
    "Teach moum deck your controller": "コントローラーを moum deck に覚えさせます",
    "Controller Setup walks you through each control: pick a part on the diagram, move or press the control, and it is learned. The S2 MK3, DDJ-400 and DDJ-FLX4 are ready as they are - calibrating them is optional (do it if a fader or knob feels off). Any other MIDI or HID controller needs this once.":
        "Controller Setup では、図の上で部位を選び、コントロールを動かすか押すだけで学習できます。S2 MK3、DDJ-400、DDJ-FLX4 はそのまま使えます - キャリブレーションは任意です (フェーダーやノブの感触がおかしいときに行ってください)。それ以外のMIDI / HIDコントローラーは、一度だけ行う必要があります。",
    "No controller connected": "コントローラーが接続されていません",
    "You can still open Controller Setup and register a controller later.": "Controller Setupは後からでも開いて登録できます。",
    "Open Controller Setup…": "Controller Setupを開く…",
    "Ready": "準備完了",
    "Needs mapping": "割り当てが必要",
    "Your music": "音楽の場所",
    "Add a folder or import iTunes": "フォルダーを追加するか、iTunesを読み込み",
    "Point moum deck at the folder with your music; it scans in the background and analyses tracks (BPM, key, beat grid) the first time they are loaded. You can also import an iTunes / Music library XML. Both can be done later from the File menu.":
        "音楽が入っているフォルダーを指定すると、バックグラウンドでスキャンし、トラックは初めてロードするときに解析 (BPM・キー・ビートグリッド) されます。iTunes / Music ライブラリのXMLを読み込むこともできます。どちらも後からファイルメニューで行えます。",
    "Add music folder…": "音楽フォルダーを追加…",
    "Added": "追加済み",
    "You're all set": "準備完了です",
    "Have a good set": "いいセットを",
    "Controller": "コントローラー",
    "Master output": "マスター出力",
    "Headphones": "ヘッドホン",
    "Music": "音楽",
    "None connected yet": "まだ接続されていません",
    "Same device as the output": "出力と同じデバイス",
    "{n} source added": "{n}件のソースを追加済み",
    "{n} sources added": "{n}件のソースを追加済み",
    "Not added yet": "まだ追加されていません",
    "Find this guide again any time under Help > Setup guide… Everything here can also be changed in Edit > Settings… and Edit > Controller Setup…":
        "このガイドは、Help > Setup guide… から、いつでも開き直せます。ここでの設定は、Edit > Settings… と Edit > Controller Setup… でも変更できます。",
}


JA_UPDATE = {
    "Update available": "Update available",
    "View on GitHub": "GitHubで見る",
    "Skip this version": "このバージョンをスキップ",
    "Later": "あとで",
    "Update now": "今すぐアップデート",
    "Close moum deck and install": "moum deck を終了してインストール",
    "moum deck {new} is available — you have {old}.": "moum deck {new} が公開されています（現在のバージョン: {old}）。",
    "moum deck {new} is available — you have {old}. Update now?": "最新版の moum deck {new} があります（現在のバージョン: {old}）。アップデートしますか？",
    "The update has been downloaded and checked. moum deck will close, install it and start again by itself. This takes about a minute.":
        "アップデートをダウンロードして確認しました。moum deck をいったん終了してインストールし、自動で起動し直します。1分ほどかかります。",
    "Restart and update": "再起動してアップデート",
    "GitHub only answers 60 update checks an hour from one connection, and that limit has been reached. Please try again after {time}.":
        "GitHub への確認は、同じ回線から1時間に60回までです。その上限に達しました。{time} 以降にもう一度お試しください。",
    "GitHub only answers 60 update checks an hour from one connection, and that limit has been reached. Please try again in a while.":
        "GitHub への確認は、同じ回線から1時間に60回までです。その上限に達しました。しばらくしてからもう一度お試しください。",
    "When moum deck starts, it asks GitHub whether a newer release exists and tells you if so. Nothing else is sent. You decide whether to install it.":
        "moum deck は起動時に GitHub で新しいリリースがあるかを確認し、あればお知らせします。ほかの情報は送信しません。インストールするかどうかはご自身で選べます。",
    "Updated to moum deck {version}.": "moum deck {version} にアップデートしました。",
    "The update to moum deck {new} did not finish - this is still {old}. You can try again from Help > Check for updates...":
        "moum deck {new} へのアップデートが完了しませんでした（現在も {old} です）。ヘルプ › Check for updates... からもう一度お試しください。",
    "Update": "Update",
    "moum deck {version} is available": "moum deck {version} が公開されています",
    "What's new": "What's new",
    "No release notes were provided.": "リリースノートはありません。",
    "There is no installer for this computer attached to the release. \"Update now\" opens the release page so you can download it yourself.":
        "このリリースには、お使いのパソコン用のインストーラーが添付されていません。「Update now」を押すとリリースのページが開くので、そこから自分でダウンロードしてください。",
    "Downloading": "Downloading",
    "The installer is downloading in the background. You can keep using moum deck; the audio is not affected.":
        "インストーラーをバックグラウンドでダウンロードしています。そのまま moum deck を使えます。音には影響しません。",
    "Starting download...": "ダウンロードを開始しています...",
    "Ready to install": "Ready to install",
    "The installer has been downloaded and checked. moum deck will close, then the installer starts. Start moum deck again when it has finished.":
        "インストーラーのダウンロードと確認が済みました。moum deck を終了してからインストーラーが起動します。インストールが終わったら、moum deck をもう一度起動してください。",
    "Update failed": "Update failed",
    "The update could not be downloaded or did not pass the check ({reason}). Nothing was installed. Please try again later or download it from the release page.":
        "アップデートをダウンロードできなかったか、確認に通りませんでした（{reason}）。何もインストールされていません。しばらくしてからもう一度試すか、リリースのページからダウンロードしてください。",
    "The installer could not be started. Please run the downloaded installer yourself or download it from the release page.":
        "インストーラーを起動できませんでした。ダウンロードしたインストーラーを自分で実行するか、リリースのページからダウンロードしてください。",
    "{reason}\n\nInstalling the update closes moum deck and would cut the music. Continue anyway?":
        "{reason}\n\nアップデートをインストールすると moum deck が終了し、音が途切れます。それでも続けますか？",
    "A recording is running.": "録音中です。",
    "A deck is playing.": "デッキが再生中です。",
    "Check for updates...": "アップデートを確認...",
    "Check for updates": "アップデートを確認",
    "Checking for updates...": "アップデートを確認しています...",
    "Update checks are not set up in this build.": "このビルドではアップデートの確認が設定されていません。",
    "You're up to date (moum deck {version}).": "最新の状態です（moum deck {version}）。",
    "Could not reach GitHub. Check your internet connection and try again.":
        "GitHub に接続できませんでした。インターネット接続を確認して、もう一度試してください。",
    "The installer for this computer has no published checksum, so moum deck will not install it automatically. \"Update now\" opens the release page instead.":
        "お使いのパソコン用のインストーラーにはチェックサムが公開されていないため、moum deck は自動ではインストールしません。「Update now」を押すと、代わりにリリースのページが開きます。",
    "No release was found in the update repository. Please check the update settings of this build.":
        "アップデート用のリポジトリにリリースが見つかりませんでした。このビルドのアップデート設定を確認してください。",
    "Updates": "アップデート",
    "On": "オン",
    "Off": "オフ",
    "Check now": "今すぐ確認",
    "Check at start-up": "起動時に確認",
}
