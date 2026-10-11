moum deck - start-up splash artwork
====================================

Put your artwork in this folder; no code change is needed.

  splash.png      The splash image. Shown at its own pixel size, centred on the screen.
                  Recommended: 720 x 420 px (any size works), PNG, sRGB.
                  Rounded corners / transparency: transparent pixels are shown as such.
  splash@2x.png   Optional. The same design at double resolution (1440 x 840 for a
                  720 x 420 layout) for HiDPI screens (Windows scaling 200%, Retina Mac).
  splash.json     Optional. Settings for the two text lines moum deck draws over the image:
                  the version and the start-up status ("Loading library..."). Remove a line
                  by setting show_version / show_status to false. Positions are in pixels of
                  splash.png (top-left corner of the text).

  Example splash.json:
  {
    "show_version": true,
    "show_status": true,
    "text_color": "#f2ece4",
    "status_color": "#e7e7e7",
    "version_pos": [40, 352],
    "status_pos": [40, 376],
    "font_size": 12,
    "min_seconds": 3.0,
    "linger_seconds": 1.5
  }

min_seconds: the splash stays at least this long after it appears; linger_seconds: and at
least this long after loading has finished (both 0 = close as soon as the window is up).
status_color is optional (the status line then uses text_color).

Current artwork: _design/splash_v01 (splash.png / splash@2x.png are rendered from its SVG
without the two sample text lines; splash.json puts the app's lines where the design has them).

Leave room at the bottom-left (about 40 px from the left, the bottom 70 px) for the two
lines, or move them with version_pos / status_pos.

With no splash.png, a placeholder (the name "moum deck" and the version) is drawn.
The version number comes from src/moum_deck/__init__.py (__version__).

Packaging: this folder must be shipped with the app like ui/fonts (include the whole
moum_deck/ui/splash directory as package data).
