# TinyASR by language

Measured on 28 December 2026 for the optional [TinyASR](https://github.com/dkaraush/tinyasr) engine, revision `39021c53`.
The app shows the two rates of the chosen language in Advanced settings.

**Clips:** 50 recordings of different sentences per language (45 for Icelandic) from the test part of
[FLEURS](https://huggingface.co/datasets/google/fleurs), clearly read speech. We do not know whether TinyASR was trained on
FLEURS, so its rates may be better here than on your recordings. Noise, music, dialect and talking over each other were not measured.

**Compared with:** Whisper Large v3 Turbo through faster-whisper, beam 5. TinyASR ran with beam 4, as in the app.
Amharic and other languages in which Whisper repeats itself ran without its temperature retries.

**Error rate:** changed, missing and extra words per 100 words of the reference, without case and punctuation. Languages written
without spaces are counted in characters. A rate above 100 means more extra words than the reference has.
The interval is the 95 % range of the difference (TinyASR minus Whisper) from resampling the clips.

63 languages from 32 model files are offered:

| Language | Model file | Counted in | Clips | TinyASR % | Whisper Turbo % | Difference, 95 % | Fewer errors |
|---|---|---|---:|---:|---:|---|---|
| Afrikaans | `nl-sv-no-da-is-af` | words | 50 | 17.2 | 30.7 | -17.2 to -10.1 | TinyASR |
| Amharic | `am` | words | 50 | 18.2 | 121.2 | -112.0 to -95.5 | TinyASR |
| Arabic | `ar` | words | 50 | 5.1 | 10.3 | -7.9 to -2.9 | TinyASR |
| Armenian | `ka-hy` | words | 50 | 6.7 | 46.1 | -45.2 to -33.2 | TinyASR |
| Azerbaijani | `tr-az` | words | 50 | 9.8 | 21.1 | -14.1 to -8.4 | TinyASR |
| Belarusian | `be` | words | 50 | 12.2 | 51.6 | -44.1 to -34.1 | TinyASR |
| Bengali | `bn` | words | 50 | 13.6 | 88.4 | -82.2 to -68.7 | TinyASR |
| Bosnian | `bg-sr-hr-bs-sl-mk` | words | 50 | 6.0 | 13.1 | -9.5 to -4.8 | TinyASR |
| Bulgarian | `bg-sr-hr-bs-sl-mk` | words | 50 | 7.8 | 10.5 | -4.5 to -0.7 | TinyASR |
| Chinese (simplified) | `zh` | characters | 50 | 10.1 | 9.3 | -0.5 to +1.9 | no clear difference |
| Croatian | `bg-sr-hr-bs-sl-mk` | words | 50 | 8.3 | 11.4 | -5.5 to -0.6 | TinyASR |
| Czech | `pl-cs-sk` | words | 50 | 8.3 | 11.1 | -5.3 to -0.7 | TinyASR |
| Danish | `nl-sv-no-da-is-af` | words | 50 | 16.9 | 13.5 | -0.6 to +8.2 | no clear difference |
| Dutch | `nl-sv-no-da-is-af` | words | 50 | 12.9 | 6.8 | +4.0 to +8.5 | Whisper |
| English | `en-ru-uk` | words | 50 | 6.4 | 4.5 | +0.7 to +3.6 | Whisper |
| Estonian | `hu-fi-et` | words | 50 | 12.0 | 19.2 | -10.9 to -3.5 | TinyASR |
| Finnish | `hu-fi-et` | words | 50 | 8.5 | 6.6 | +0.2 to +3.9 | Whisper |
| French | `fr-de` | words | 50 | 8.8 | 6.8 | +0.2 to +3.7 | Whisper |
| Georgian | `ka-hy` | words | 50 | 13.5 | 103.2 | -94.5 to -85.8 | TinyASR |
| German | `fr-de` | words | 50 | 7.7 | 3.3 | +2.9 to +6.1 | Whisper |
| Greek | `el` | words | 50 | 8.5 | 11.6 | -4.6 to -1.7 | TinyASR |
| Gujarati | `gu-bn-pa-si-or-as` | words | 50 | 19.4 | 79.9 | -64.9 to -55.8 | TinyASR |
| Hebrew | `he` | words | 50 | 22.1 | 29.9 | -10.3 to -5.5 | TinyASR |
| Hindi | `hi-mr-ur` | words | 50 | 10.2 | 31.1 | -24.3 to -17.6 | TinyASR |
| Hungarian | `hu-fi-et` | words | 50 | 14.0 | 14.8 | -3.2 to +1.2 | no clear difference |
| Icelandic | `nl-sv-no-da-is-af` | words | 45 | 10.6 | 21.0 | -14.1 to -7.0 | TinyASR |
| Indonesian | `id-ms` | words | 50 | 4.7 | 6.7 | -4.0 to -0.3 | TinyASR |
| Italian | `en-es-it-pt` | words | 50 | 4.8 | 2.9 | +0.8 to +3.0 | Whisper |
| Japanese | `ja` | characters | 50 | 6.9 | 4.8 | +0.5 to +3.5 | Whisper |
| Kannada | `ta-te-kn-ml` | words | 50 | 17.0 | 70.2 | -57.8 to -48.8 | TinyASR |
| Kazakh | `kk-ky` | words | 50 | 11.6 | 19.9 | -13.4 to -2.5 | TinyASR |
| Khmer | `en-km` | characters | 50 | 8.0 | 93.0 | -88.6 to -82.0 | TinyASR |
| Korean | `ko` | characters | 50 | 3.7 | 3.8 | -1.2 to +0.7 | no clear difference |
| Kyrgyz | `kk-ky` | words | 50 | 10.8 | – | – | – |
| Lao | `th-lo` | characters | 50 | 12.8 | 134.8 | -148.2 to -101.7 | TinyASR |
| Latvian | `lt-lv` | words | 50 | 6.0 | 19.6 | -16.5 to -10.7 | TinyASR |
| Lithuanian | `lt-lv` | words | 50 | 9.9 | 26.3 | -19.8 to -12.8 | TinyASR |
| Macedonian | `bg-sr-hr-bs-sl-mk` | words | 50 | 5.6 | 19.6 | -21.3 to -8.5 | TinyASR |
| Malay | `id-ms` | words | 50 | 8.6 | 6.9 | +0.0 to +3.6 | no clear difference |
| Malayalam | `ta-te-kn-ml` | words | 50 | 19.6 | 97.9 | -84.2 to -71.7 | TinyASR |
| Marathi | `hi-mr-ur` | words | 50 | 19.2 | 81.4 | -68.1 to -56.1 | TinyASR |
| Mongolian | `mn` | words | 50 | 13.9 | 93.6 | -83.5 to -75.9 | TinyASR |
| Myanmar (Burmese) | `my` | characters | 50 | 5.7 | 97.2 | -93.1 to -90.0 | TinyASR |
| Norwegian | `nl-sv-no-da-is-af` | words | 50 | 13.6 | 10.7 | -2.2 to +9.1 | no clear difference |
| Persian | `fa` | words | 50 | 7.3 | 19.7 | -15.8 to -9.3 | TinyASR |
| Polish | `pl-cs-sk` | words | 50 | 8.5 | 6.7 | -0.2 to +4.0 | no clear difference |
| Portuguese (Portugal, Brazil) | `en-es-it-pt` | words | 50 | 6.3 | 4.3 | +0.9 to +3.0 | Whisper |
| Punjabi | `gu-bn-pa-si-or-as` | words | 50 | 17.5 | 88.7 | -75.8 to -67.1 | TinyASR |
| Romanian | `ro-sq` | words | 50 | 11.8 | 11.5 | -2.8 to +3.1 | no clear difference |
| Russian | `en-ru-uk` | words | 50 | 7.7 | 5.7 | -0.5 to +5.2 | no clear difference |
| Serbian | `bg-sr-hr-bs-sl-mk` | words | 50 | 6.8 | 11.9 | -7.1 to -3.1 | TinyASR |
| Slovak | `pl-cs-sk` | words | 50 | 5.5 | 10.0 | -7.3 to -1.9 | TinyASR |
| Slovenian | `bg-sr-hr-bs-sl-mk` | words | 50 | 11.6 | 23.0 | -14.7 to -8.0 | TinyASR |
| Spanish | `en-es-it-pt` | words | 50 | 5.1 | 3.0 | +1.1 to +3.1 | Whisper |
| Swedish | `nl-sv-no-da-is-af` | words | 50 | 15.1 | 8.7 | +3.6 to +9.3 | Whisper |
| Tajik | `tg` | words | 50 | 8.7 | 125.7 | -147.7 to -97.9 | TinyASR |
| Tamil | `ta-te-kn-ml` | words | 50 | 24.9 | 67.6 | -48.7 to -36.1 | TinyASR |
| Telugu | `ta-te-kn-ml` | words | 50 | 20.4 | 83.0 | -68.5 to -56.7 | TinyASR |
| Thai | `th-lo` | characters | 50 | 11.4 | 14.8 | -7.9 to +1.6 | no clear difference |
| Turkish | `tr-az` | words | 50 | 5.6 | 5.8 | -1.9 to +1.3 | no clear difference |
| Ukrainian | `en-ru-uk` | words | 50 | 6.5 | 6.4 | -1.4 to +1.6 | no clear difference |
| Urdu | `hi-mr-ur` | words | 50 | 14.2 | 21.7 | -9.7 to -5.5 | TinyASR |
| Vietnamese | `vi` | words | 50 | 6.0 | 10.1 | -6.3 to -2.2 | TinyASR |

**Not offered:** Albanian (not measured), Uzbek (39 % wrong words), Central Kurdish (30 %), Odia (24 %), Assamese (21 %) and Cantonese (10 % wrong characters): the rate is too high
or the app's language list has no clear entry for them.

## Long recordings

Now and then the engine returned nothing for a whole sentence in a long file, although it wrote the same sentence when it heard it alone.
The app therefore reads a stretch of 3 to 60 seconds without words once more and keeps the answer only when it has the pace of speech.
Joined files of 50 sentences, 9 to 13 minutes each:

| Language | Errors before % | Errors with the second reading % |
|---|---:|---:|
| Hindi | 16.1 | 11.2 |
| Thai | 13.3 | 7.0 |
| Japanese | 9.5 | 8.5 |
| Persian | not measured | 7.4 |
| Korean | not measured | 3.9 |
| Turkish | 6.2 | 6.2 |
| German | 8.2 | 8.2 |
| Arabic | 5.0 | 5.0 |
| Chinese | 10.9 | 10.9 |
| Russian | 7.4 | 6.9 |
| Spanish | 4.7 | 4.7 |
| French | 9.0 | 9.0 |
| English (58 minutes, other sentences) | not measured | 9.8 |

Word times are estimates. Japanese has none: its lines are timed by phrase.

In 45-second pieces of 13 songs without singing, the second reading added nothing in Persian, English, Thai or Japanese.
The Japanese model itself wrote a stray はい in seven of them.

Harder sound, twelve sentences each in Persian, English, Hindi, Japanese, Arabic and Thai, with the first reading only and with both:

- Gaps of 4 to 30 seconds filled with backwards talk, noise or tones: the second reading added nothing. The first one wrote one stray
  word each in English, Japanese and Thai.
- The same speech through a telephone band, without its tone as in whispering, slowed to 60 % and 30 dB quieter: 11 of 24 runs
  improved, by 1.7 to 16 points, and none got worse. Very quiet Persian and English stayed poor (42 % and 74 %).

Real conversations, overlapping talk and singing were not measured.
