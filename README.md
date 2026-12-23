<p align="center">
  <img src="offline/ui/senada.svg" width="112" height="112" alt="Senada logo">
</p>

<h1 align="center">Senada</h1>

<p align="center">
  Translate text and live speech on your Windows PC. No account, no API key, and nothing you type or say is
  sent online.
</p>

<p align="center">
  <img src="docs/senada/live.png" width="900" alt="Senada's Live audio page: Indonesian speech from the computer's speakers, transcribed and translated into English">
</p>

## What it does

- **Text.** Type or paste, and the translation appears as you type. 202 languages, with Indonesian, Korean
  and English up front.
- **Live audio.** Senada listens to what the computer plays (a video call, a lecture, a film) or to the
  microphone, writes down what is said and translates it. Words show about a second after a sentence ends,
  and the sentence still being spoken shows in grey. If you plug in a headset or switch speakers, it follows.
- **Floating subtitles.** A small bar over any window shows the latest line.
- **Recordings.** Every session is saved as a bilingual transcript you can search and export as text,
  SRT subtitles or a Markdown table. A video or audio file can be translated the same way.
- **Penalar** (**Reasoner** in the English app). An optional local language model (Gemma 4) that translates
  what was meant rather than word for word. It uses the lines before to fix misheard names and terms, knows
  common slang, and lets you choose **Everyday** or **Formal** wording.
- **Fix.** Press **Fix** under a wrong translation, or beside a line of a session, and write over it. A
  finished translation is kept as you wrote it. If you write what was meant instead, in any language,
  Senada translates again to say that. The same text then always gets your words.
- **Your words.** A list of names and terms to spell your way, and your own slang dictionary.
- The app itself speaks Indonesian, English or Korean.

<p align="center">
  <img src="docs/senada/text.png" width="900" alt="Senada's Text page: an English sentence translated into everyday Indonesian">
</p>

## How it works

Everything runs on your computer, using open models downloaded once from the Models page:

| Part | Model | Size |
| --- | --- | --- |
| Hearing | Whisper large-v3 turbo (or small / base) | 0.15 to 1.6 GB |
| Translation | NLLB-200 1.3B (or 600M) | 0.6 to 1.4 GB |
| Penalar, optional | Gemma 4 E4B (or E2B) through llama.cpp | 3.1 to 4.8 GB |

On an NVIDIA card with 6 GB, Whisper turbo and Gemma 4 E4B take turns: Penalar has the card while you
type and makes room for Whisper while Senada listens. Without a card it runs on the CPU, more slowly.

The window itself is drawn by WebView2, a part of Windows. It asks Microsoft for its own settings when it
opens; your words are not in that request.

## Install

You need Windows 10 or 11 (64-bit) and Python 3.12.

1. Download this repository and open the `offline` folder.
2. Run `setup.cmd` once. It creates the Python environment inside that folder.
3. Open Senada from the Start menu or with `Senada.lnk`. It opens in Indonesian; the menu at the top right
   changes that.
4. On the **Models** page, download a translator and a listener; add Penalar if you want it. With an
   NVIDIA card, press **Enable GPU** there too (553 MB).

The full guide, in Indonesian, is in [offline/README.md](offline/README.md).

## Credits and licences

Senada is a fork of [**Cicada**](https://github.com/wquguru/cicada) by wquguru (Apache-2.0). It keeps
Cicada's engine (`linux/cicada/core`) unchanged; the rest of this repository is Senada's own, in `offline/`.
Cicada's apps for Mac, Windows, Linux and Android live on in the upstream repository.

- Buttons and controls: [Sakuga VFX](https://github.com/finktheartist/sakuga-vfx) by Justin Finkelman (MIT)
- NLLB-200 by Meta: CC-BY-NC 4.0, **non-commercial use only**
- Whisper by OpenAI: MIT
- Gemma 4 by Google: Apache-2.0, run with llama.cpp (MIT)
- Word lists for language detection: counted in [Tatoeba](https://tatoeba.org) sentences (CC BY 2.0 FR)

The code is under the Apache License 2.0 ([LICENSE](LICENSE)). All notices are in
[offline/NOTICE.md](offline/NOTICE.md).
