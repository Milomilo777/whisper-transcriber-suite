# Design principles

How the interface looks, speaks and behaves. The toolkit is Tkinter with the sv-ttk theme (ADR 0005 in
[DECISIONS.md](DECISIONS.md)). At least part of every rule marked
**(test)** is checked by the suite; the others are for review. What the app is for: [PRODUCT.md](PRODUCT.md).

## Structure

- **Main controls first.** A tab shows what most people need; the rest sits under **More options**
  (`app/widgets/disclosure.py`). The open or closed state is remembered. **(test)** `tests/app/test_disclosure.py`
- **Advanced settings: everyday settings open, expert ones closed but findable** by section links and search. A group
  with a setting in use opens by itself. **(test)** `tests/app/test_advanced_layout.py`
- **One accented button per view**, for the main action (`Accent.TButton`). Proposed: no test checks it,
  and the existing windows have not been counted.
- **The window must fit small screens.** The main window's minimum is 960 x 640 before display scaling (`minsize` in
  `app/app.py`); first-run windows and Advanced stay inside the work area at every scale.
  **(test)** `tests/app/test_display_theme.py`

## Colour

- No literal `#rrggbb` outside `app/theme/`. Take a name from `app/theme/tokens.py`.
  **(test)** `test_no_literal_hex_colour_outside_the_theme_package` in `tests/app/test_theme.py`
- Colours with a dark variant are read through `themed(tokens.X)`, so a theme switch can recolour them.
  **(test)** `test_dark_variant_colours_are_read_through_themed` in `tests/app/test_display_theme.py`
- Contrast: text at least 4.5:1, icons and large text at least 3:1, in both themes and on tinted rows. A new colour is
  added to the test. **(test)**
  `tests/app/test_accessibility_audit.py`, `tests/app/test_accent_button_contrast.py`
- Colour never carries the meaning alone; a word or an icon says it too. Review only.
- Running on the CPU is normal, so its badge is grey, not a warning. **(test)**
  `test_a_plain_cpu_badge_is_grey_not_a_warning` in `tests/app/test_accessibility_audit.py`

## Type, spacing, icons

- Four type roles: `caption`, `body`, `strong`, `title`. Ask with `fonts.font(widget, role)` (`app/theme/fonts.py`);
  do not write a font tuple in new code.
- Spacing steps are 4, 8, 12, 16, 24 and 32 (`SPACE_XS` to `SPACE_XXL` in `app/theme/tokens.py`). Much existing code
  still uses plain numbers; use the steps in new code and when you touch a layout.
- On Windows the interface font is Segoe UI, not "Segoe UI Variable", which draws right-to-left words in the wrong order
  (`app/theme/script_fonts.py`, `docs/ARCHITECTURE.md` "Platform traps").
- Icons come from the one declared set in `assets/icons/`, with SVG sources. **(test)** `tests/app/test_theme.py`

## Messages

- **Information does not interrupt.** New messages such as "saved" or "copied" are notices along the bottom edge: they leave by
  themselves, stay under the mouse and never take the keyboard focus (`app/widgets/notice.py`).
  Some older ones, such as "No match" in the transcript viewer, are still message boxes.
  **(test)** `tests/app/test_notice.py`
- **Dialogs are for decisions**: questions, errors that need action, consent, possible loss of data.
- **The safe answer is the default.** Return on "Cancel transcription?" must not cancel it. A new yes/no dialog has to be
  classified. **(test)** `tests/app/test_confirm_defaults.py`
- **The update bar is quiet**: once per launch, no focus, not while a job runs, "Later" and "Skip this version" are
  respected. The Store edition has none. **(test)** `tests/app/test_update_bar.py`
- An error says what happened and what the person can do next, in words they know. No traceback on screen. Review only.
- A long job always shows that it is alive: progress, and time left once it can be estimated (`docs/SPEED_METER.md`).
- Status is honest. The offline line says "unknown" when it could not look; it never says "clean" without a check
  (`docs/WORK_OFFLINE.md`).

## Words

- Short, plain, whole sentences. Few new strings: each one is translated into 41 other languages.
- Every visible text goes through `_()`: no f-strings, no sentences glued from pieces, counts through `ngettext`
  (`docs/TRANSLATING.md` "Rules for code"). **(test)** `tests/app/test_i18n_app_walk.py` and the `test_i18n_wave_*` files
- Name a control in help text exactly as it is written on the control.
- Buttons say what they do ("Start web access"), not "OK", where there is a choice.

## Right-to-left

- The whole layout is mirrored for Arabic, Persian, Hebrew by `app/rtl_layout.py`, once, after a window is built.
- A row added later goes through `rtl_layout.pack_kw` or `rtl_layout.grid_kw`. Paths, links, times and log lines stay
  left to right (`rtl_layout.keep_ltr`). **(test)** `tests/app/test_rtl_layout.py`, `tests/app/test_rtl_wiring.py`
- Text files and the clipboard get `i18n.plain()`, without invisible direction marks (`docs/TRANSLATING.md`).

## Keyboard and speed

- New controls work with Tab, Return and Space as well as with the mouse. New clickable text uses `make_link`
  (`app/widgets/disclosure.py`), which also shows the focus. Some older links in About, Report a problem and Advanced still
  react to the mouse only. Tested only for section links, disclosures and notices.
- Only the Tk thread touches widgets, and it should not wait for a disk, a network or a model. Work runs elsewhere
  and comes back through a queue (`docs/ARCHITECTURE.md` "Threading rules"). On Linux, sound is read in a
  thread that does nothing else, because the sound server drops what is not read in time (`core/recorder.py`).

## Check a visual change

1. Look at the running app, not only the code: light and dark, 100 % and 150 % scaling, English and one right-to-left
   language: set the environment variable `WTS_UI_LANGUAGE` to `fa`, then start the app (commands for each shell:
   [TRANSLATING.md](TRANSLATING.md)).
2. Use a separate profile, so your own settings stay as they are: set `WTS_PROFILE_DIR` to an empty folder in the same way
   (`docs/TESTING.md`).
   Usage statistics are on in a new profile: untick **Help > Usage statistics** there, so that test runs are not counted.
3. Try a language with long labels (German, Finnish) as well as English.
4. Put a before and an after screenshot in the pull request.
