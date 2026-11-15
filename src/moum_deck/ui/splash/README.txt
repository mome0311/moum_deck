moum deck - start-up splash artwork
====================================

Put your artwork in this folder; no code change is needed.

  splash.png      The splash panel image. Shown at its own pixel size, centred on the screen.
                  Current design: 560 x 340 px (any size works), PNG, sRGB, square corners.
                  The app cuts it to rounded corners (radius 24) and draws the drop shadow
                  (0 30px 80px rgba(60,50,40,.22)) in a 56 px transparent margin around it, so the
                  window is (width + 112) x (height + 112). Do not put corners or a shadow
                  in the image. (PANEL_RADIUS / SHADOW_MARGIN / SHADOW_SPEC in ui/splash.py.)
  splash@2x.png   Optional. The same design at double resolution (1120 x 680 for a
                  560 x 340 layout) for HiDPI screens (Windows scaling 200%, Retina Mac).
  splash.json     Optional. Settings for the live part moum deck draws over the image
                  while it starts (see below). Every key is optional; the defaults are the
                  splash_v02 design. Positions are in pixels of splash.png, measured from
                  the panel's top-left corner (not from the window's, which has the margin).

The live part (drawn by the app, not part of the image):
  - progress bar (bar_rect, bar_radius, bar_bg, bar_fill) and the percentage (percent_pos,
    right-aligned), advanced at each start-up step
  - the start-up status text, e.g. "Opening library..." (status_pos, left edge)
  - the library line: a dot + "MOUM PLAYER DB . CONNECTED" (shared library opened, teal
    #3cc4b8), "... OFFLINE" (temporary in-memory library, red #ff6b5e), "... CONNECTING"
    (not known yet, grey #57514b). db_dot = [centre x, centre y, radius],
    db_text_pos = left edge, db_colors = colours
  Fonts: status and percentage 13 px / weight 600 (the percentage uses tabular digits); the
  DB line and the version 11 px / weight 700 with 0.06 em letter spacing (Inter Tight Bold).
  - the app version, e.g. "v2.1.1" (version_pos, right-aligned; from moum_deck.__version__)
  Since splash_v02, status_pos and version_pos are given as baselines (version_pos = right
  edge). Delete or rewrite an old splash.json (the earlier files used top-left corners).
  Values of the wrong type are ignored (a warning is logged) and the default is used.
  Text positions are baselines. The whole live part is drawn at live_opacity (0.9).
  show_status / show_version / show_progress / show_db = false hide a part.

  Example splash.json (shortened):
  {
    "text_color": "#f1ede8",
    "muted_color": "#ada59c",
    "bar_rect": [40, 241, 480, 5],
    "status_pos": [40, 270],
    "version_pos": [520, 307],
    "font_size": 13,
    "small_font_size": 11,
    "min_seconds": 3.0,
    "linger_seconds": 1.5
  }

min_seconds: the splash stays at least this long after it appears; linger_seconds: and at
least this long after loading has finished (both 0 = close as soon as the window is up).
status_color is optional (the status text then uses text_color).

Current artwork: _design/splash_v02. splash.png / splash@2x.png are rendered from its SVG
without the group id="live" (the part the app draws itself); the "M" logo stays (it is
vector already). Re-render with:  python tools/render_splash.py

With no splash.png, a placeholder (the name "moum deck") is drawn, with the same live part.

Packaging: this folder must be shipped with the app like ui/fonts (include the whole
moum_deck/ui/splash directory as package data).
