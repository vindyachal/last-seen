# Open-source parts

`setup.sh` downloads these. They are not copied into this repository, except the list of towns.

| Part | Version | Used for | Licence |
|---|---|---|---|
| [llama.cpp](https://github.com/ggml-org/llama.cpp) | b13648 | Runs the vision model | MIT |
| [Qwen3-VL-2B-Instruct](https://huggingface.co/Qwen/Qwen3-VL-2B-Instruct-GGUF) | Q4_K_M | Describes pictures, understands questions | Apache 2.0 |
| [whisper.cpp](https://github.com/ggml-org/whisper.cpp) through [pywhispercpp](https://github.com/absadiki/pywhispercpp) | 1.3.3 | Speech to text | MIT |
| [Whisper small](https://github.com/openai/whisper) | q5_1 | Speech model | MIT |
| [OpenCV](https://github.com/opencv/opencv-python) | 5.1.0.95 | Reads cameras and videos, notices changes | Apache 2.0 (package: MIT; includes FFmpeg, LGPL 2.1) |
| [NumPy](https://numpy.org) | 2.0.2 | Picture maths | BSD 3-Clause |
| [GeoNames](https://www.geonames.org) `cities1000` | December 2026 | Town names, shortened into `places.tsv.gz` | CC BY 4.0 |

The room in `docs/screenshot.png` is [Coffee Table](https://stocksnap.io/photo/coffee-table-8JQITZ05LX), CC0.
