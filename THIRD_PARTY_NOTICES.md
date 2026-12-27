# Third-Party Notices

cost-xray is licensed under the MIT License (see [LICENSE](LICENSE)). It incorporates or adapts
work from the projects below, whose licenses are reproduced/linked here as required.

## Adapted source

**llm-interceptor** — https://github.com/chouzz/llm-interceptor — MIT License, Copyright (c) 2025-2026 chouzz.
The SSE-parsing and request/response redaction approach was adapted from this project. Its MIT
license requires that its copyright and permission notice be retained; see the upstream
[LICENSE](https://github.com/chouzz/llm-interceptor/blob/main/LICENSE) for the authoritative
text.

## Vendored data

**litellm** — https://github.com/BerriAI/litellm — MIT License, Copyright (c) 2023 Berri AI. We bundle a snapshot of
its `model_prices_and_context_window.json` price map as the offline pricing source (the package
itself is not a dependency) and refresh it at runtime from the upstream copy. Its MIT license is
retained; see the upstream [LICENSE](https://github.com/BerriAI/litellm/blob/main/LICENSE).

## Runtime dependencies

Source installs fetch dependencies from PyPI. Windows binaries bundle their runtime dependencies.
The installed edition keeps license texts, notices and versions in `_internal/notices`.

- **mitmproxy** — https://github.com/mitmproxy/mitmproxy — MIT License. The local capture engine,
  including the local CA used for locked-endpoint agents.
- **tiktoken** — https://github.com/openai/tiktoken — MIT License.
- **mitmproxy_rs** — [MIT License](https://github.com/mitmproxy/mitmproxy_rs/blob/v0.12.16/LICENSE), Copyright (c) 2022, Fabio Valentini and Maximilian Hils.
- **rich** / **textual** — https://github.com/Textualize — MIT License.
- **PySide6-Essentials** / **shiboken6** — https://pypi.org/project/PySide6-Essentials/ — Qt for Python, installed with the Windows dashboard. See the license files in the installed distributions.

The Windows builds use the unmodified Qt shared libraries and Python bindings under the
GNU LGPL version 3. The distribution includes the LGPL and GPL texts. See the
[Qt sources](https://download.qt.io/archive/qt/) and
[Qt for Python sources](https://download.qt.io/official_releases/QtForPython/).
The installed edition loads the shared libraries from `_internal/PySide6`. To rebuild
with alternative compatible libraries, adjust the pins in `windows/requirements-build.txt`
and run `windows/build.ps1`. The builds include the public
[o200k_base vocabulary](https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken)
used by tiktoken.

The MIT permission notice and warranty disclaimer in [LICENSE](LICENSE) also apply to
the MIT components credited above with their respective copyright notices.
