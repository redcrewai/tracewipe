# Third-Party Notices

TraceWipe includes the following third-party software.

## watermarks-remover

| | |
|---|---|
| Project | [watermarks-remover](https://github.com/guillaumemeyer/watermarks-remover) |
| Version | v0.7.0 (commit `321d93d2efd6a8b26915c5eb5193d9d1701e2c4b`) |
| Files | `image_meta.py`, `common.py`, `container_meta.py` |
| Location | `src/tracewipe/_vendor/watermarks_remover/` |
| License | MIT |
| Copyright | Copyright (c) 2026 Guillaume Meyer and contributors |

The files are included without modification. The full license text is in
[`src/tracewipe/_vendor/watermarks_remover/LICENSE`](src/tracewipe/_vendor/watermarks_remover/LICENSE).

## Fonts

The web interface uses two fonts that are bundled in
`src/tracewipe/fonts/`. The files are included without modification.

| Font | Version | File | License |
|------|---------|------|---------|
| [JetBrains Mono](https://github.com/JetBrains/JetBrainsMono) | v2.304 (commit `cd5227bd1f61dff3bbd6c814ceaf7ffd95e947d9`) | `JetBrainsMono-Regular.woff2` | SIL Open Font License 1.1, in [`JetBrainsMono-OFL.txt`](src/tracewipe/fonts/JetBrainsMono-OFL.txt) |
| [Cormorant Garamond](https://github.com/CatharsisFonts/Cormorant) | v4.002 (commit `b149467f785bc38e5417b68faa2d32bac8d7db5f`) | `CormorantGaramond-SemiBold.woff2` | SIL Open Font License 1.1, in [`CormorantGaramond-OFL.txt`](src/tracewipe/fonts/CormorantGaramond-OFL.txt) |

The copyright lines in the font licenses are:

- Copyright 2020 The JetBrains Mono Project Authors
  (https://github.com/JetBrains/JetBrainsMono)
- Copyright 2015 the Cormorant Project Authors
  (github.com/CatharsisFonts/Cormorant)

## Dependencies

TraceWipe installs the following packages from PyPI. They are not part of
this repository, and each one has its own license. The tables list direct
dependencies only, and these packages install others with their own licenses.

| Package | License |
|---------|---------|
| [Gradio](https://pypi.org/project/gradio/) | Apache-2.0 |
| [lxml](https://pypi.org/project/lxml/) | BSD-3-Clause |
| [NumPy](https://pypi.org/project/numpy/) | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |
| [Pillow](https://pypi.org/project/pillow/) | MIT-CMU |
| [pypdf](https://pypi.org/project/pypdf/) | BSD-3-Clause |
| [Rich](https://pypi.org/project/rich/) | MIT |

The optional Stable Diffusion decoder installs these packages as well.

| Package | License |
|---------|---------|
| [opencv-python-headless](https://pypi.org/project/opencv-python-headless/) | Apache-2.0 |
| [PyWavelets](https://pypi.org/project/PyWavelets/) | MIT AND BSD-3-Clause |
| [invisible-watermark](https://pypi.org/project/invisible-watermark/) | MIT |

`invisible-watermark` is installed with `--no-deps`, so PyTorch and the full
OpenCV package are not installed. Prebuilt opencv-python-headless packages
bundle FFmpeg, which is licensed under the LGPL-2.1.
