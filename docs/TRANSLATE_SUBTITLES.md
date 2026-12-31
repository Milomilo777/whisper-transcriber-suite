# Translate subtitles

Open **File → Translate subtitles…** and select an SRT, WebVTT or transcript JSON file. To work
from the transcript you are editing, choose **Translate subtitles…** on the viewer's **AI Tools**
tab, or **Subtitle Quality** if there is no AI tab. The editor takes a copy of the lines as they
are when you open it. Later viewer edits do not change that copy. In a narrow window, the tabs
may be labelled **AI** and **Quality**.

Choose the language you are writing in, or type a code such as `es` or `zh-Hans`. Choose **Open**.
The app remembers the last language you opened. You can supply the translation yourself offline,
without a language model. The optional AI tool that makes a bilingual SRT is a separate action.

## Draft empty lines with TinyTranslate (unreleased after 2.8.0)

Choose the original language and a different supported target language. Select **Translate missing
lines**. Allow the required model files to download on first use. Translation runs locally and
leaves filled lines alone. Use **Cancel** to stop processing.

Review the machine drafts before saving. **Clear machine drafts** removes suggestions you have
not edited or kept. Keep or clear existing suggestions before switching the original language.

## Work through the lines

1. Select a row. Read the full original above the typing box. Long lines can appear shortened in the
   table. When you start from the viewer, double-click a row to go to that point in the recording.
2. Type your translation. **Ctrl+Enter** (**Command+Return** on Mac) keeps it in the draft and moves to the next line. Selecting
   another row or closing the window also keeps your edit. A crash can lose what you are still typing.
3. Use **Ctrl+F** (**Command+F** on Mac) to search both columns. **Find next** wraps to the beginning. **Next untranslated line**
   takes you to a line you still need to translate.
4. Review the warning symbol beside a time. The translation may be too long for a line or too fast
   to read in the time available. The warning does not block saving.

## Continue later

Open the same subtitles and choose the same language. The app remembers your place, even after
a move or rename. Two files with identical lines, speakers and times use the same draft. The app
keeps the original lines, translations, times and source paths in the local data folder under
`translation-drafts`. Moving the subtitle file to another computer does not move that folder.

Changing the source starts a separate draft. The app looks for an earlier version at the same path
or one with most lines in common. If only the times changed, translations follow the lines in order.
After a text edit, the app copies only unchanged text with the same speaker that occurs once in
each version. Review the copied lines in context, especially if you reused a filename. Check the
empty lines for repeats and changes. Reopening the old version still finds its draft.

If another window has changed the draft, copy your unsaved text before closing. Decline the
discard question to keep typing or copying. Reopen the draft to see the other window's work.

## Save a subtitle file

Choose **Save**. If any lines are empty, you can include the original text in their place or
cancel and keep translating. This leaves the gaps empty in your draft.

A WebVTT input produces WebVTT. SRT and transcript JSON produce SRT. For example, translating
`talk.srt` into Spanish creates `talk.es.srt` beside it. A number is added if that name is taken.
Choose another name or folder if the name is too long or the folder is unavailable.

The new file uses plain UTF-8 text and the original times to the nearest millisecond, including
overlaps. Styles and positions are left out. If the original file changes or disappears before
you save, reopen it to use its latest contents, or choose a name for a copy made from the old
text and times. For JSON, check that every line has text and both times, with the end at or
after the start. Fix any reported line in the source before opening it again.
