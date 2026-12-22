"""Japanese strings: main window, header, deck, mixer, library, key config, setlist."""

JA_MAIN = {
    # ---- menus ----
    "&File": "ファイル(&F)",
    "Scan folder...": "フォルダーをスキャン...",
    "Import iTunes/Music...": "iTunes/Music を読み込み...",
    "Analyze all (unanalysed)": "すべて解析 (未解析のみ)",
    "Export library as CSV...": "ライブラリをCSVで書き出し...",
    "Export setlist image...": "セットリスト画像を書き出し...",
    "Export play history image...": "再生履歴の画像を書き出し...",
    "Start / stop recording": "録音の開始 / 停止",
    "Exit": "終了",
    "&Edit": "編集(&E)",
    "Controller Setup...": "Controller Setup...",
    "Key Config...": "キー設定...",
    "Settings...": "設定...",
    "&Workspace": "ワークスペース(&W)",
    "2 Decks": "2デッキ",
    "4 Decks": "4デッキ",
    "Columns layout (1a)": "左右配置 (1a)",
    "Rows layout (1b)": "上下配置 (1b)",
    "Waveform zoom in": "波形を拡大",
    "Waveform zoom out": "波形を縮小",
    "Dark mode": "ダークモード",
    "Light mode": "ライトモード",
    "Language": "言語",
    "&Help": "ヘルプ(&H)",
    "Setup guide...": "セットアップガイド...",
    "About moum deck": "moum deck について",
    "macOS permissions...": "macOSの権限...",
    # ---- dialogs / messages ----
    "Select a folder to scan": "スキャンするフォルダーを選択",
    "Select iTunes/Music Library.xml": "iTunes/Music の Library.xml を選択",
    "Export library as CSV": "ライブラリをCSVで書き出し",
    "Export library": "ライブラリの書き出し",
    "Could not write {path}:\n{exc}": "{path}に書き込めません:\n{exc}",
    "Exported {n} tracks to {path}": "{n}曲を{path}に書き出しました",
    "Export setlist image": "セットリスト画像を書き出し",
    '"{title}" has no tracks yet.': "「{title}」にはまだトラックがありません。",
    "Create a playlist first.": "先にプレイリストを作成してください。",
    "Playlist:": "プレイリスト:",
    "Play history": "再生履歴",
    "A DJ application. The Traktor Kontrol S2 MK3 (HID) is specifically supported; any class-compliant MIDI DJ controller is auto-detected, and any controller can be mapped and calibrated in Settings › Calibrate… (Controller Setup). The Pioneer DDJ-400 and DDJ-FLX4 have a built-in default mapping.":
        "DJアプリケーションです。Traktor Kontrol S2 MK3 (HID) に専用対応しており、クラスコンプライアントなMIDI DJコントローラーは自動検出されます。どのコントローラーも Settings › Calibrate… (Controller Setup) で割り当て・キャリブレーションできます。Pioneer DDJ-400 と DDJ-FLX4 には標準マッピングが組み込まれています。",
    "Font: Inter Tight (SIL Open Font License 1.1).": "フォント: Inter Tight (SIL Open Font License 1.1)。",
    "See README_ja.md for details, known limitations, and real-hardware verification steps.":
        "詳細、既知の制限、実機での確認手順は README_ja.md を参照してください。",
    "macOS permissions": "macOSの権限",
    "If controller input doesn't respond on macOS, check:": "macOSでコントローラーの入力が反応しない場合は、次を確認してください:",
    "System Settings > Privacy & Security > Input Monitoring > moum deck":
        "システム設定 > プライバシーとセキュリティ > 入力監視 > moum deck",
    "See README_ja.md §2 for the full checklist (this needs real-hardware verification - see README_ja.md §7 ★VERIFY list).":
        "詳しいチェックリストは README_ja.md §2 を参照してください (実機での確認が必要です - README_ja.md §7 の★VERIFY 一覧を参照)。",
    "Save recording as": "録音を保存",
    "Recording saved: {path}": "録音を保存しました: {path}",
    "Recording saved": "録音を保存しました",
    "Audio: {path}": "音声: {path}",
    "Video: {path}": "映像: {path}",
    "Show in Explorer": "エクスプローラーで開く",
    "Show in Finder": "Finder で表示",
    "Recording saved (audio only): {path}": "録音を保存しました (音声のみ): {path}",
    "Writing the recording to disk...": "録音ファイルを書き込んでいます...",
    "Audio error: {n} blocks played as silence ({msg}). Details are in the log.":
        "音声エラー: {n} ブロックを無音で再生しました ({msg})。詳しくはログにあります。",
    "Recording audio and video to {path}": "音声と映像を録画中: {path}",
    "Also save each deck's tracks as separate files": "デッキごと・曲ごとのファイルも保存する",
    "For laying the mix out in a DAW such as Ableton Live. Next to the recording, a folder \"(decks)\" gets one WAV per track and deck, in the sound that went into the master (fader and crossfader included), with its start position in the name and in positions.json. Dry: the sound before GAIN, EQ, FILTER, FX and the fader, so the mix can be done again in the DAW. The movements of the controls are saved as automation.csv in both cases. Uses about 1.3 GB per hour per deck. The partner PC's decks are not included.":
        "Ableton Live などの DAW でミックスを組み直すための機能です。録音の隣の「(decks)」フォルダに、曲とデッキごとの WAV を保存します。開始位置は名前と positions.json に入ります。「聴こえた音」はマスターに入った音（フェーダーとクロスフェーダーを含む）、「ドライ」は GAIN・EQ・FILTER・FX・フェーダーより前の音で、DAW でミックスをやり直せます。つまみやフェーダーの動きは、どちらの場合も automation.csv に保存します。1デッキあたり1時間で約 1.3 GB 使います。パートナー PC のデッキは含みません。",
    "As heard": "聴こえた音", "Dry": "ドライ",
    "What the deck files hold": "デッキごとのファイルの中身",
    "Could not start the separate deck files:\n{exc}": "デッキごとのファイルを始められませんでした:\n{exc}",
    "Only {gb:.1f} GB of disk space is left; the deck files may not fit a long set.":
        "ディスクの空きが {gb:.1f} GB しかありません。長いセットではデッキごとのファイルが収まらないかもしれません。",
    "The deck files lost {n} blocks (the disk was too slow); the recording itself is not affected.":
        "デッキごとのファイルで {n} ブロックが欠けました (ディスクが追いつきませんでした)。録音そのものには影響しません。",
    "Deck files saved: {path}": "デッキごとのファイルを保存しました: {path}",
    "The separate deck files stopped: the disk is nearly full. The recording goes on.":
        "ディスクの空きがほとんどないため、デッキごとのファイルを止めました。録音は続きます。",
    "The separate deck files stopped: {msg}. The recording goes on.":
        "デッキごとのファイルを止めました: {msg}。録音は続きます。",
    "DAW outputs": "DAW 出力",
    "Every deck on its own channels, to record live in a DAW": "デッキごとに別のチャンネルへ出して、DAW でリアルタイムに録音する",
    "Send each deck to its own channels": "デッキごとに別のチャンネルへ出す",
    "Device": "デバイス",
    "(choose a device)": "(デバイスを選ぶ)",
    "Channels {a}-{b} (then the next pairs)": "チャンネル {a}-{b} から (以降は次のペア)",
    "Deck A goes to": "デッキ A の出力先",
    "What is sent": "送る音",
    "Pick a device with enough channels: 2 per deck (4 for two decks, 8 for four). A multi-channel audio interface works, and so does a virtual device such as VoiceMeeter Potato (Windows) or BlackHole (Mac). In the DAW, make one track per deck and choose the matching input pair, then record. Decks A, B, C, D take the pairs in that order. As heard: after the fader and crossfader, as in the master. Dry: before GAIN, EQ, FILTER, FX and the fader.":
        "チャンネル数が足りるデバイスを選んでください。1デッキあたり2チャンネルです (2デッキで4、4デッキで8)。多チャンネルのオーディオインターフェースのほか、VoiceMeeter Potato (Windows) や BlackHole (Mac) などの仮想デバイスも使えます。DAW では、デッキごとにトラックを1つ作って対応する入力ペアを選び、録音します。デッキ A・B・C・D はこの順にペアを使います。「聴こえた音」はマスターと同じくフェーダーとクロスフェーダーの後、「ドライ」は GAIN・EQ・FILTER・FX・フェーダーの前の音です。",
    "DAW outputs: choose a device first.": "DAW 出力: 先にデバイスを選んでください。",
    "Could not open the deck outputs on {device}:\n{exc}\n\nThe other outputs are not affected. Pick a device with enough channels (2 per deck).":
        "{device} でデッキ出力を開けませんでした:\n{exc}\n\nほかの出力には影響しません。チャンネル数が足りるデバイスを選んでください (1デッキあたり2チャンネル)。",
    "DAW outputs could not be opened on {device}: {exc}": "DAW 出力を {device} で開けませんでした: {exc}",
    "DAW outputs are on: {device}, {n} channels": "DAW 出力を開始しました: {device}、{n} チャンネル",
    "Recording audio only (video is off in Rec settings): {path}":
        "音声のみを録音中 (録画設定で映像がオフです): {path}",
    "dropped {n} blocks": "{n}ブロック欠落",
    "error: {msg}": "エラー: {msg}",
    "Recording: {problems}": "録音: {problems}",
    "No track to load - the list is empty": "ロードするトラックがありません - リストが空です",
    "Waveform: {n} beats": "波形: {n}拍",
    "{label} connected": "{label}が接続されました",
    "disconnected": "切断されました",
    "Not connected · Decks {letters}": "未接続 · デッキ {letters}",
    "{kind} · Decks {letters}": "{kind} · デッキ {letters}",
    "USB drive": "USBドライブ",
    "Could not read {mount}: {exc}": "{mount}を読み込めません: {exc}",
    "USB drive removed": "USBドライブが取り外されました",
    "The library database could not be used: {detail}": "ライブラリのデータベースを使用できませんでした: {detail}",
    "The library database is damaged and could not be set aside, possibly because another app "
    "such as moum player has it open. Quit that app and restart moum deck. Until then a temporary "
    "library is used and changes are not saved.\n\n{detail}":
        "ライブラリのデータベースが壊れていますが、退避できませんでした。moum playerなど他のアプリが"
        "データベースを開いている可能性があります。そのアプリを終了してからmoum deckを起動し直してください。"
        "それまでは一時的なライブラリを使うため、変更は保存されません。\n\n{detail}",
    "The library database is in use by another app (such as moum player), so a temporary "
    "library is used for now. moum deck opens the real one by itself as soon as it is free. "
    "Changes made until then are not saved; if you make any, restart moum deck to open the "
    "real library.":
        "ライブラリのデータベースを他のアプリ（moum playerなど）が使用中のため、今は一時的なライブラリを"
        "使っています。使えるようになったら、moum deckが自動で本来のライブラリに切り替えます。"
        "それまでの変更は保存されません。変更した場合は、moum deckを起動し直すと本来のライブラリが開きます。",
    "The library is open now: changes are saved again.": "ライブラリを開けました。変更はまた保存されます。",
    "Another app (such as moum player) kept the library busy for too long, so {n} file(s) in "
    "this folder were not read:\n{path}\n\nOnce that app has finished, open Settings > Library "
    "and press Rescan for this folder.":
        "他のアプリ（moum playerなど）がライブラリを長く使用していたため、このフォルダの{n}個のファイルを"
        "読み込めませんでした:\n{path}\n\nそのアプリの処理が終わってから、設定 > ライブラリ で"
        "このフォルダの「再スキャン」を押してください。",
    "Scan stopped part way: {n} added/updated, {k} left for later":
        "スキャンを途中で止めました: {n}曲を追加/更新、{k}個は後で読み込みます",
    "Scan stopped part way ({k} file(s) left) because another app is using the library; "
    "moum deck tries again shortly: {path}":
        "他のアプリがライブラリを使用中のため、スキャンを途中で止めました（残り{k}個）。"
        "少し後でもう一度読み込みます: {path}",
    "Scanning a folder again: {path}": "フォルダをもう一度スキャンしています: {path}",
    "Scan stopped part way: {k} file(s) left": "スキャンを途中で止めました: 残り{k}個",
    "{n} file(s) in this folder were not read because another app (such as moum player) kept "
    "the library busy, and the folder cannot be found now (a drive may have been removed):"
    "\n{path}\n\nOnce it is back, open Settings > Library and press Rescan for this folder.":
        "他のアプリ（moum playerなど）がライブラリを長く使用していたため、このフォルダの{n}個のファイルを"
        "読み込めませんでした。今はフォルダが見つかりません（ドライブが外された可能性があります）:"
        "\n{path}\n\nフォルダが戻ったら、設定 > ライブラリ でこのフォルダの「再スキャン」を押してください。",
    "MIDI controllers can't be used: the MIDI library (python-rtmidi) could not be loaded. "
    "This happens on a Python it has no build for, such as Python 3.13; the installer "
    "version includes it. HID controllers still work.":
        "MIDI コントローラーは使えません: MIDI の部品（python-rtmidi）を読み込めませんでした。"
        "対応していない Python（Python 3.13 など）で起動したときに起こります。インストーラー版には"
        "含まれています。HID のコントローラーは使えます。",
    "MIDI controllers can't be used right now: the system's MIDI service reported an "
    "error. moum deck tries again by itself; if this stays, restart moum deck. "
    "HID controllers still work.":
        "今は MIDI コントローラーが使えません: OS の MIDI 機能がエラーを返しました。"
        "moum deck が自動でやり直します。直らない場合は moum deck を起動し直してください。"
        "HID のコントローラーは使えます。",
    "Scanning a folder another app added: {path}": "他のアプリが追加したフォルダをスキャンしています: {path}",
    "{mount} was written by a newer moum deck. It can be read, but update this app to be safe.":
        "{mount}は新しいバージョンのmoum deckで作成されています。読み込めますが、安全のためアプリを更新してください。",
    "The library was written by a newer moum deck. It can be read, but update this app to be safe.":
        "ライブラリは新しいバージョンのmoum deckで作成されています。読み込めますが、安全のためアプリを更新してください。",
    "The USB drive holding deck {deck}'s track was removed while playing.":
        "デッキ{deck}のトラックが入ったUSBドライブが、再生中に取り外されました。",
    "Collection": "コレクション",
    "USB · {name}": "USB · {name}",
    "Recent": "最近",
    "PC": "PC",
    # ---- library jobs / sources ----
    "Another library task is still running - wait or cancel it.": "別のライブラリ処理が実行中です - 終わるまで待つか、キャンセルしてください。",
    "Cancelling...": "キャンセル中...",
    "Scanning": "スキャン中",
    "Importing": "読み込み中",
    "Analyzing": "解析中",
    "Reading tags": "タグ読み込み中",
    "Scanning  counting files...": "スキャン中  ファイルを数えています...",
    "Importing  reading library file...": "読み込み中  ライブラリファイルを読んでいます...",
    "Reading tags  starting...": "タグ読み込み  開始中...",
    "Library": "ライブラリ",
    "The task stopped with an error:\n{err}": "処理がエラーで停止しました:\n{err}",
    "Scan": "スキャン",
    "Some files could not be read:\n{names}": "読み込めなかったファイルがあります:\n{names}",
    "Scan cancelled: {n} added/updated": "スキャンをキャンセルしました: {n}曲を追加/更新",
    "Scan finished: {n} added/updated": "スキャンが完了しました: {n}曲を追加/更新",
    "Tag update cancelled: {n} tracks": "タグ更新をキャンセルしました: {n}曲",
    "Tag update finished: {n} tracks": "タグ更新が完了しました: {n}曲",
    "Import cancelled: {n} tracks": "読み込みをキャンセルしました: {n}曲",
    "Import finished: {n} tracks": "読み込みが完了しました: {n}曲",
    "Analysis": "解析",
    "Analysis cancelled: {n} analysed": "解析をキャンセルしました: {n}曲を解析",
    "Analysis finished: {n} analysed": "解析が完了しました: {n}曲を解析",
    ", {k} failed": "、{k}曲が失敗",
    "{k} track(s) could not be analysed:\n{names}": "{k}曲を解析できませんでした:\n{names}",
    "{path} was not found - plug the drive in or remove this source.":
        "{path}が見つかりません - ドライブを接続するか、このソースを削除してください。",
    "{n} track will be removed from the moum deck library.": "moum deck のライブラリから{n}曲を削除します。",
    "{n} tracks will be removed from the moum deck library.": "moum deck のライブラリから{n}曲を削除します。",
    "{n} of them is in a playlist and will be taken out of it too.": "そのうち{n}曲はプレイリストに入っており、そこからも削除されます。",
    "{n} of them are in playlists and will be taken out of them too.": "そのうち{n}曲はプレイリストに入っており、そこからも削除されます。",
    "Cue points, loops, beat grids and play history saved for these tracks are deleted as well.":
        "これらのトラックに保存されているキューポイント、ループ、ビートグリッド、再生履歴も削除されます。",
    "{n} track stays because another folder or library still includes it.": "{n}曲は、別のフォルダーまたはライブラリにも含まれているため残ります。",
    "{n} tracks stay because another folder or library still includes them.": "{n}曲は、別のフォルダーまたはライブラリにも含まれているため残ります。",
    "Your music files on disk are not touched. Adding the source again brings the tracks back, but not their playlists or saved cues.":
        "ディスク上の音楽ファイルには一切触れません。ソースをもう一度追加するとトラックは戻りますが、プレイリストや保存したキューは戻りません。",
    "Remove from library": "ライブラリから削除",
    'Stop loading "{path}"?': "「{path}」の読み込みをやめますか？",
    "iTunes / Music library": "iTunes / Music ライブラリ",
    "Remove": "削除",
    "Removed {n} track from the library": "ライブラリから{n}曲を削除しました",
    "Removed {n} tracks from the library": "ライブラリから{n}曲を削除しました",
    # ---- preview / playlists / loading ----
    "Preview in phones": "ヘッドホンでプレビュー",
    "Stop preview": "プレビュー停止",
    "Preview": "プレビュー",
    "Could not preview this track:\n{msg}": "このトラックをプレビューできません:\n{msg}",
    "Prepare": "準備",
    '"{title}" is on a USB drive - playlists only hold tracks from this computer':
        "「{title}」はUSBドライブにあります - プレイリストにはこのコンピューターのトラックだけ入れられます",
    'Added "{title}" to "{name}"': "「{title}」を「{name}」に追加しました",
    '"{title}" is already in "{name}"': "「{title}」は既に「{name}」に入っています",
    'Added {a} of {b} tracks to "{name}"': "{b}曲中{a}曲を「{name}」に追加しました",
    " (the rest were already there or are on a USB drive)": " (残りは追加済み、またはUSBドライブ上のトラックです)",
    "Deck {letter} has no track loaded to add to a playlist": "デッキ{letter}にはプレイリストに追加できるトラックがロードされていません",
    'Could not find "{title}" in the library': "ライブラリに「{title}」が見つかりません",
    'Still loading "{title}" to deck {letter}...': "「{title}」をデッキ{letter}にロード中です...",
    'Loading "{title}" to deck {letter}...': "「{title}」をデッキ{letter}にロード中...",
    'Loaded "{title}" to deck {letter}': "「{title}」をデッキ{letter}にロードしました",
    "Load error": "ロードエラー",
    "Could not load a file into deck {letter}:\n{msg}": "デッキ{letter}にファイルをロードできません:\n{msg}",
    "No controller": "未接続",
    "TRACK ENDING": "終了間近",
    "PLAYING": "再生中",
    "CUED": "待機",
    # ---- audio output ----
    "Auto · {frames} · {ms} ms": "自動 · {frames} · {ms} ms",
    "{frames} · {ms} ms": "{frames} · {ms} ms",
    "Out · {owner}": "出力 · {owner}",
    "Audio buffer auto-adjust failed: {exc}": "オーディオバッファーの自動調整に失敗しました: {exc}",
    "Audio output": "オーディオ出力",
    "Could not open the output device:\n{exc}": "出力デバイスを開けません:\n{exc}",
    "Audio buffer auto-adjusted to {size} ({ms} ms)": "オーディオバッファーを{size}に自動調整しました ({ms} ms)",
    "Monitor/cue output": "モニター/キュー出力",
    "Master output is working, but the monitor/cue device could not be opened:\n{details}":
        "マスター出力は動作していますが、モニター/キューデバイスを開けませんでした:\n{details}",
    "Playback continues normally through the main output; pick a different monitor device in Preferences (some host APIs, e.g. WDM-KS, don't support this kind of stream - try the same device under WASAPI or MME/DirectSound instead).":
        "メイン出力からの再生は通常どおり続きます。設定で別のモニターデバイスを選んでください (WDM-KSなど一部のホストAPIはこの種のストリームに非対応です - 同じデバイスをWASAPIまたはMME/DirectSoundで試してください)。",
    "No output device selected for the master controller - playing through the system default output. Pick the device in Preferences.":
        "マスターコントローラーの出力デバイスが選択されていないため、システム既定の出力で再生しています。設定でデバイスを選んでください。",
    "Monitor/cue output: {notes}": "モニター/キュー出力: {notes}",
}

JA_HEADER_DECK_MIXER = {
    # ---- header ----
    "Not connected": "未接続",
    "2 decks": "2デッキ",
    "4 decks · B2B": "4デッキ · B2B",
    "Columns": "左右",
    "Rows": "上下",
    "● Rec": "● 録音",
    "Settings": "設定",
    "MASTER OUT": "マスター出力",
    "BUFFER": "バッファー",
    # ---- deck ----
    "No track loaded": "トラックなし",
    "Drop a track here": "ここにトラックをドロップ",
    "Drag onto a playlist to add this track.": "プレイリストにドラッグすると、この曲を追加できます。",
    "SYNC": "シンク",
    "KEY LOCK": "キーロック",
    "KEY": "キー",
    "TAP": "タップ",
    "GRID": "グリッド",
    "Follow the master deck's tempo and beat (the deck that has played the longest)": "マスターデッキ（一番長く再生しているデッキ）のテンポと拍に合わせ続けます",
    "Key lock: change the tempo without changing the pitch": "キーロック: ピッチを変えずにテンポを変えます",
    "Quantize: snap cues and loops to the beat grid": "クオンタイズ: キューとループをビートグリッドに合わせます",
    "Tap along with the beat to set the tempo": "ビートに合わせてタップしてテンポを設定します",
    "Grid edit: drag the waveform or the jog to slide the beat grid (Shift = fine)":
        "グリッド編集: 波形かジョグをドラッグしてビートグリッドをずらします (Shift = 微調整。ジョグ+Shift = BPM)",
    "Slide the beat grid {ms} ms earlier": "ビートグリッドを {ms} ms 早めます",
    "Slide the beat grid {ms} ms later": "ビートグリッドを {ms} ms 遅らせます",
    "Set a bar line (beat 1) exactly at the playhead, keeping the BPM":
        "BPMはそのまま、再生位置にぴったり小節の頭(1拍目)を置きます",
    "Lower the grid BPM by 0.01 (Shift: 0.1); the beat at the playhead stays put":
        "グリッドのBPMを0.01下げます (Shift: 0.1)。再生位置の拍は動きません",
    "Raise the grid BPM by 0.01 (Shift: 0.1); the beat at the playhead stays put":
        "グリッドのBPMを0.01上げます (Shift: 0.1)。再生位置の拍は動きません",
    "Double the grid BPM (the analyser found half the tempo)":
        "グリッドのBPMを2倍にします (解析が半分のテンポを拾ったとき)",
    "Halve the grid BPM (the analyser found double the tempo)":
        "グリッドのBPMを半分にします (解析が倍のテンポを拾ったとき)",
    "Undo the last grid edit": "直前のグリッド編集を元に戻します",
    "Reset the grid to the one analysed for this track": "この曲を解析したときのグリッドに戻します",
    "Analyse this track again and replace the grid with the result":
        "この曲をもう一度解析し、結果でグリッドを置き換えます",
    "Re-analysing the beat grid...": "ビートグリッドを再解析しています...",
    "Could not re-analyse this track": "この曲を再解析できませんでした",
    "Beat grid re-analysed: {bpm} BPM": "ビートグリッドを再解析しました: {bpm} BPM",
    "LOOP": "ループ",
    "Loop {beats} beats · {state}": "Loop {beats}拍 · {state}",
    "on": "オン",
    "off": "オフ",
    "BEAT JUMP": "ビートジャンプ",
    "HOT CUE": "ホットキュー",
    "{n} beats": "{n}拍",
    "TEMPO": "テンポ",
    "WIDE": "ワイド",
    "Elapsed {t}": "経過 {t}",
    "beats": "拍",
    "jump": "ジャンプ",
    "Cue {n}": "CUE {n}",
    # ---- mixer ----
    "AUTO ±0.0 dB": "オート ±0.0 dB",
    "AUTO {sign}{db} dB": "オート {sign}{db} dB",
    "GAIN": "ゲイン",
    "HI": "HI",
    "MID": "MID",
    "LOW": "LOW",
    "FILTER": "フィルター",
    "CUE/MST": "CUE/MST",
    "VOL": "音量",
    "LIMITER": "リミッター",
    "MASTER": "マスター",
    "FX": "FX",
    "Echo": "エコー",
    "Reverb": "リバーブ",
    "Flanger": "フランジャー",
    "Crush": "クラッシュ",
    "Arm {name}. Then turn a channel's FILTER knob away from the centre to bring the effect in on that channel.":
        "{name}を選択します。続いてチャンネルのフィルターノブを中央から回すと、そのチャンネルにエフェクトがかかります。",
    "PHONES": "ヘッドホン",
    "Smooth": "スムース",
    "Linear": "リニア",
    "Sharp": "シャープ",
    # ---- key config ----
    "Key Config": "キー設定",
    "Press a key…": "キーを押してください…",
    "Action": "操作",
    "Key": "キー",
    "(unbound)": "(未割り当て)",
    "Deck {deck}: {action}": "デッキ{deck}: {action}",
    "Play / Pause": "再生 / 一時停止",
    "Play / pause": "再生 / 一時停止",
    "Cue": "キュー",
    "Sync": "シンク",
    "Key Lock": "キーロック",
    "Hot Cue 1": "ホットキュー1",
    "Hot Cue 2": "ホットキュー2",
    "Hot Cue 3": "ホットキュー3",
    "Hot Cue 4": "ホットキュー4",
}

JA_LIBRARY = {
    "{n} track · {order}": "{n}曲 · {order}",
    "{n} tracks · {order}": "{n}曲 · {order}",
    "Playlist order": "プレイリスト順",
    "Album order": "アルバム順",
    "Search title, artist, genre, key": "タイトル、アーティスト、ジャンル、キーで検索",
    "ANALYZE ALL": "すべて解析",
    "Analyze all": "すべて解析",
    ("A deck is playing. Analysing every track not analysed yet keeps the computer busy "
     "for a while and can make the sound stutter.\n\nStart now?"):
        "デッキが再生中です。未解析の曲をすべて解析すると、しばらくパソコンに負荷がかかり、音が途切れることがあります。\n\n今すぐ始めますか？",
    "Analyse BPM / key / waveform of every track not analysed yet": "未解析のすべてのトラックのBPM・キー・波形を解析します",
    "SETLIST IMAGE...": "セットリスト画像...",
    "Export this playlist as a setlist image": "このプレイリストをセットリスト画像として書き出します",
    "CANCEL": "キャンセル",
    "SELECTED": "選択中",
    "SELECTED · {src}": "選択中 · {src}",
    "No track selected": "トラック未選択",
    "Click a row": "行をクリック",
    "(untitled)": "(無題)",
    "Add to playlist": "プレイリストに追加",
    "GENRE": "ジャンル",
    "SOURCES": "ソース",
    "PLAYLISTS": "プレイリスト",
    "HISTORY": "履歴",
    "+ Add folder…": "+ フォルダーを追加…",
    "+ Import Music app…": "+ ミュージックアプリを読み込み…",
    "+ New playlist": "+ 新規プレイリスト",
    "the USB drive": "USBドライブ",
    "this computer": "このコンピューター",
    "Cues, loops, grid and playlists for this track are saved on {where}.":
        "このトラックのキュー、ループ、グリッド、プレイリストは{where}に保存されます。",
    "Load to deck {letter}": "デッキ{letter}にロード",
    "Move up": "上へ移動",
    "Move down": "下へ移動",
    "Reorder: clear search / click # for playlist order": "並べ替え: 検索を消すか、# をクリックしてプレイリスト順にしてください",
    "Analyze selected": "選択を解析",
    "Analyze selected ({n})": "選択を解析 ({n})",
    "New playlist": "新規プレイリスト",
    "Playlist name:": "プレイリスト名:",
    "New playlist...": "新規プレイリスト...",
    "Export setlist image…": "セットリスト画像を書き出し…",
    "Rename...": "名前を変更...",
    "Delete": "削除",
    "Rename playlist": "プレイリスト名の変更",
    "Delete playlist": "プレイリストを削除",
    "Delete this playlist? Tracks themselves are not deleted.": "このプレイリストを削除しますか？トラック自体は削除されません。",
    ('"{name}" comes from moum player. If you delete it here, it comes back the '
     'next time moum player sends it - delete it in moum player to remove it for '
     'good.\n\nDelete it here anyway? Tracks themselves are not deleted.'):
        ('「{name}」は moum player のプレイリストです。ここで削除しても、moum player が次にこのプレイリストを送ると戻ります。'
         '完全に消すには moum player で削除してください。\n\nここで削除しますか？トラック自体は削除されません。'),
    # column headers
    "TITLE": "タイトル",
    "ARTIST": "アーティスト",
    "ALBUM": "アルバム",
    "BPM": "BPM",
    "#": "#",
    "RATING": "評価",
    "TIME": "時間",
    "SOURCE": "ソース",
    # setlist export dialog / image
    "Untitled": "無題",
    "{n} track": "{n}曲",
    "{n} tracks": "{n}曲",
    "No tracks": "トラックなし",
    "Square 1080x1080": "正方形 1080x1080",
    "Portrait 1080x1350": "縦長 1080x1350",
    "Story 1080x1920": "ストーリー 1080x1920",
    "Light (paper)": "ライト (ペーパー)",
    "Dark (ink)": "ダーク (インク)",
    "Show BPM / key": "BPM / キーを表示",
    "Show track numbers": "トラック番号を表示",
    "Copy to clipboard": "クリップボードにコピー",
    "Save PNG…": "PNGを保存…",
    "Save setlist image": "セットリスト画像を保存",
    "Format": "フォーマット",
    "Theme": "テーマ",
    "Size": "サイズ",
    "Subtitle (date / venue)": "サブタイトル (日付 / 会場)",
    "1 page": "1ページ",
    "Recording": "録音",
    "Recording to {path}": "{path} に録音しています",
    "Could not record to {folder}:\n{exc}\n\nChoose where to save this recording; the folder can be changed in Settings > Recording.":
        "{folder} に録音できませんでした:\n{exc}\n\nこの録音の保存先を選んでください。保存先フォルダーは 設定 > 録音 で変更できます。",
    "Where ● Rec saves the master mix": "● Rec でマスター音を保存する場所",
    "Choose folder…": "フォルダーを選択…",
    "Open folder": "フォルダーを開く",
    "Use default": "既定に戻す",
    "Recording folder": "録音フォルダー",
    "ADDED": "追加日",
    "Hot cue {n} deleted": "ホットキュー{n}を削除しました",
    "All 8 hot cues are in use - delete one first": "ホットキューは8個すべて使用中です。先にどれかを削除してください",
    "Rename hot cue": "ホットキューの名前を変更",
    "Name:": "名前:",
    "Jump to hot cue {n}": "ホットキュー{n}へ移動",
    "Move here": "ここへ移動",
    "Move to playhead": "再生位置へ移動",
    "Colour": "色",
    "Orange": "オレンジ", "Blue": "ブルー", "Yellow": "イエロー", "Red": "レッド",
    "Green": "グリーン", "Purple": "パープル", "Black": "ブラック", "Pink": "ピンク",
    "Delete hot cue {n}": "ホットキュー{n}を削除",
    "Set hot cue {n} at playhead": "再生位置にホットキュー{n}を設定",
    "Add hot cue here": "ここにホットキューを追加",
    "Rename…": "名前を変更…",
    "Hot cue: click an empty pad to set it at the playhead, click a set pad to jump / preview. Shift+click or the x in the corner deletes it; right-click to move, rename or recolour.":
        "ホットキュー: 空のパッドをクリックすると再生位置に設定、設定済みのパッドをクリックするとジャンプ／プレビュー。Shift+クリックか右上の×で削除、右クリックで移動・名前変更・色の変更ができます。",
    "Remove from playlist": "プレイリストから削除",
    "Remove from playlist ({n})": "プレイリストから削除 ({n})",
    'Removed {n} track(s) from "{name}"': "「{name}」から{n}曲を削除しました",
    "Clear the search to change the playlist order.": "プレイリストの順番を変えるには、検索をクリアしてください。",
    "The list is sorted by a column. Click # to go back to the playlist order, then drag.":
        "列で並べ替え中です。「#」をクリックしてプレイリスト順に戻してから、ドラッグしてください。",
    "Recordings are saved here as WAV files named by date and time (moum_deck_YYYYMMDD_HHMMSS.wav), without asking. Only the master output is recorded; the headphone cue is not.":
        "録音は確認なしでここに保存されます（日時入りのWAVファイル: moum_deck_YYYYMMDD_HHMMSS.wav）。録音されるのはマスター出力だけで、ヘッドホンのキュー音は含まれません。",
    "Library view": "ライブラリ表示",
    "FULL": "全画面",
    "BACK": "戻る",
    "Library view - press Esc or BACK to return": "ライブラリ表示です。Esc か BACK で元の画面に戻ります",
    "Library view: hide the decks and use the whole window (Ctrl+L, Esc to go back)":
        "ライブラリ表示: デッキを隠して、ウィンドウ全体をライブラリにします（Ctrl+L、Esc で戻る）",
    "Drag to resize the library - double-click to reset":
        "ドラッグでライブラリの高さを変更 / ダブルクリックで初期の高さに戻す",
    '"{name}" comes from moum player - edit it there, or duplicate it to edit a copy here.':
        '「{name}」は moum player のプレイリストです。moum player で編集するか、複製してこちらでコピーを編集してください。',
    "{name} (copy)": "{name}（コピー）",
    "FROM MOUM PLAYER": "MOUM PLAYER から",
    "Duplicate to edit": "複製して編集",
    " - skipped {k} _original folder(s) (moum player's spare copies)":
        "（_original フォルダーを {k} 件飛ばしました。moum player の元ファイルの置き場所です）",
    "Tracks in _original folders": "_original フォルダー内の曲",
    "... and {n} more folder(s)": "…ほか {n} フォルダー",
    ('{n} track(s) in the library are in "_original" folders - the spare copies moum player '
     'keeps next to your music. Scans now leave these folders out.\n\n'
     'Take them out of the library? Their hot cues, loops, beat grid and play history in '
     'moum deck go with them, and they leave your playlists. The music files are not touched.'):
        ('ライブラリに「_original」フォルダー内の曲が {n} 曲あります。moum player が音楽ファイルの隣に残す元のファイルです。'
         'これからのスキャンでは、このフォルダーは読みません。\n\n'
         'ライブラリから外しますか？外すと、moum deck に保存したその曲のホットキュー・ループ・ビートグリッド・再生履歴も消え、'
         'プレイリストからも外れます。音楽ファイルそのものは消しません。'),
    "Took {n} track(s) in _original folders out of the library": "_original フォルダー内の {n} 曲をライブラリから外しました",
}
