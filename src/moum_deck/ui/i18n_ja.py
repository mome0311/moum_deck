"""Japanese translation table for ui/i18n.py (key = the exact English text).

Terminology follows Traktor / rekordbox Japanese UIs: ライブラリ, プレイリスト, 解析, ホットキュー,
ループ, ビートジャンプ, キーロック, シンク, クオンタイズ, ヘッドホン, モニター ...
"""
from .i18n_ja_app import JA_HEADER_DECK_MIXER, JA_LIBRARY, JA_MAIN
from .i18n_ja_partner import JA_PARTNER
from .i18n_ja_video import JA_VIDEO
from .i18n_ja_setup import JA_ONBOARDING, JA_SETTINGS, JA_SETUP_DIALOG, JA_UPDATE

JA: dict[str, str] = {**JA_MAIN, **JA_HEADER_DECK_MIXER, **JA_LIBRARY, **JA_SETTINGS, **JA_SETUP_DIALOG,
                      **JA_ONBOARDING, **JA_UPDATE, **JA_VIDEO, **JA_PARTNER}
