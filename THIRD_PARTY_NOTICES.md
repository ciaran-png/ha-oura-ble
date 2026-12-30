# Third-party notices

This integration is under the MIT license, see [LICENSE](LICENSE). Parts of it
come from the five projects below or follow them closely. They are under the
MIT license as well.

| Project | What comes from it |
| --- | --- |
| [sbilling/cracked-oura](https://github.com/sbilling/cracked-oura) by Sawyer Billings, commit `71dd11a33186f9420152d203eaa96a2b5851425f` | `custom_components/oura_ble/protocol.py`: reading the stored records began as a translation of `cloudflare/src/decoder.ts`. What a ring announces about itself. Frames in `tests/vectors.json` |
| [Th0rgal/open_oura](https://github.com/Th0rgal/open_oura) by Thomas Marchand, commit `ef5d6c3ac1b22e320a096dcfe4480fc10907ef6f` | `custom_components/oura_ble/protocol.py` and `session.py`: the requests, the sign-in, the layouts of the records, and that a ring can send damaged counters. Frames in `tests/vectors.json` and one test in `tests/test_session.py` |
| [danmazzella/open_health](https://github.com/danmazzella/open_health), with the copyright line of open_oura, commit `8f616ec5bdf569e7faecbcefa2b8eff6f69ae2bc` | `custom_components/oura_ble/session.py` and `analysis.py`: how a counter that started again is noticed, and that the parts of a night belong together |
| [skontzias1/oura-ring-local-home-assistant](https://github.com/skontzias1/oura-ring-local-home-assistant), commit `c90b02c2c7055f712dbd25d53edf0b66a04d5daf` | `custom_components/oura_ble/session.py` and `analysis.py`: how the records are read without a gap, how they get their time, and how a night is found. Frames in `tests/vectors.json` |
| [stanica/open-oura](https://github.com/stanica/open-oura) by Robert S, commit `8ed0bdd70f3415d8d1827b883d1bf9b4ead6c2d3` | Frames in `tests/vectors.json` |

```
MIT License

Copyright (c) 2026 Sawyer Billings
Copyright (c) 2026 Thomas Marchand
Copyright (c) 2026 The oura-ring-local-home-assistant contributors
Copyright (c) 2026 Robert S

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
