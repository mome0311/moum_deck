# 起動画面（スプラッシュ）テンプレート

moum deck を起動したときに最初に出る小さなウィンドウの画像を作るためのテンプレートです。

## ファイル

| ファイル | 内容 |
|---|---|
| `splash_template.svg` | 編集用テンプレート。レイヤーは次の4つです。<br>・`background`：背景<br>・`artwork`：アイコン・タイトル<br>・`app-text-preview`：アプリが重ねる文字の見本<br>・`guides`：ガイド線 |
| `splash_current.png` / `@2x` | 今の起動画面（アプリが表示している状態） |
| `splash_base.png` / `@2x` | 今の起動画面から、アプリが重ねる文字を除いたもの |
| `splash_guides.png` / `@2x` | 今の起動画面にガイド線を重ねたもの |

## 仕様

- **サイズ**：720 × 420 px（等倍）。高解像度画面用に 1440 × 840 px（2倍）も用意すると、文字や線がくっきり表示されます。サイズは変えても動きますが、この大きさを推奨します。
- **形式**：PNG（sRGB）。透明部分は透明のまま表示されます（角丸などに使えます）。
- **余白**：外周から 40 px の内側に、大事な要素を収めてください。
- **アプリが重ねる文字**：左下に、アプリが次の2行を描きます。
  - バージョン（例：`Version 2.0.1`）
  - 読み込み状況（例：`Loading audio engine...`）

  この範囲（左から 32〜332 px、上から約 337〜390 px。ガイドの水色の枠）は空けておいてください。
  - 文字は Inter Tight Medium、12 px、色は `#f2ece4` です。背景を明るくする場合は、色を変えられます（下記の `splash.json`）。

## 書き出し先と反映

1. 書き出す前に、SVG の `guides` レイヤーと `app-text-preview` レイヤーを非表示にしてください。
2. 次の2つの名前で書き出します。
   - `splash.png`（720 × 420）
   - `splash@2x.png`（1440 × 840、任意）
3. 書き出したファイルを `src/moum_deck/ui/splash/` に置けば、次回の起動から反映されます。コードの変更は不要です。

## 文字の位置・色を変えたいとき

`src/moum_deck/ui/splash/splash.json` を置くと、アプリが重ねる文字を調整できます（任意）。

```json
{
  "show_version": true,
  "show_status": true,
  "text_color": "#f2ece4",
  "version_pos": [40, 345],
  "status_pos": [40, 368],
  "font_size": 12,
  "min_seconds": 1.0
}
```

- 位置は `splash.png` 上のピクセルで、文字の左上を指定します。
- バージョンなどを画像に直接描き込む場合は、`show_version` / `show_status` を `false` にしてください。
- 詳細は `src/moum_deck/ui/splash/README.txt` を参照してください。
