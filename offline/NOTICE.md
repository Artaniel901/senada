# Notices

Senada (formerly Cicada Offline) is part of a fork of **Cicada** (https://github.com/wquguru/cicada),
Copyright wquguru, licensed under the Apache License 2.0 (see `../LICENSE`). It imports the
upstream Linux engine in `../linux/cicada/core` unchanged.

`ui/vendor/sakuga/` holds unmodified components from **Sakuga VFX**
(https://github.com/finktheartist/sakuga-vfx), Copyright (c) 2026 Justin Finkelman, MIT License
(see `ui/vendor/sakuga/LICENSE`).

`senada/words.tsv` lists the commonest words of 20 languages, counted in sentences from **Tatoeba**
(https://tatoeba.org), CC BY 2.0 FR, with everyday Indonesian spellings added.

Downloaded at run time, not part of this repository:

- NLLB-200 (Meta AI), CC-BY-NC-4.0: non-commercial use only. CTranslate2 conversions by OpenNMT
  and JustFrederik on Hugging Face.
- Whisper (OpenAI), MIT. CTranslate2 conversions by Systran and deepdml on Hugging Face.
- cuBLAS (NVIDIA), from the `nvidia-cublas-cu12` wheel on PyPI, under the NVIDIA software license.
- Gemma 4 E4B / E2B (Google), Apache-2.0, as 4-bit GGUF files by unsloth on Hugging Face.
- llama.cpp `llama-server` (ggml-org), MIT, the Windows Vulkan build b12721 from its GitHub release.

Python packages (see `requirements.txt`) keep their own licenses: faster-whisper (MIT),
CTranslate2 (MIT), SentencePiece (Apache-2.0), PyAV (BSD), SoundCard (BSD), pywebview (BSD),
numpy (BSD), pythonnet (MIT).
