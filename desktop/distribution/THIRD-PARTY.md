# Runtime components

The Windows package includes CPU inference and application runtimes. Model weights are downloaded only after the user selects **下载官方模型**. The checksums and upstream release tags of the binary inputs are recorded in `runtime/runtime-assets.json`. Python package versions and authorized wheel hashes are recorded in `runtime/requirements.txt`; their distribution metadata and license files are retained under `runtime/python/Lib/site-packages`.

| Component | Sources and notices |
| --- | --- |
| CPython 3.11 | [Python](https://github.com/python/cpython), [relocatable Windows build](https://github.com/astral-sh/python-build-standalone/releases/tag/20261124). See `runtime/python/LICENSE.txt`. |
| PostgreSQL 16.16 | [Build and release](https://github.com/theseus-rs/postgresql-binaries/releases/tag/16.16.0). The license, copyright, dependency notices and build manifest accompany the binaries in `runtime/postgres`. |
| Redis 7.2.16 | [Redis source](https://github.com/redis/redis/tree/7.2.16), [Windows port and build recipe](https://github.com/redis-windows/redis-windows/tree/7.2.16). See `notices/redis-COPYING.txt` and `notices/port-LICENSE.txt`. |
| MSYS2 runtime | [Source matching the distributed DLL](https://github.com/msys2/msys2-runtime/tree/8fbd9808447ee78ed485deead9b79cd1e40c07b7), [MSYS2 package recipes](https://github.com/msys2/MSYS2-packages), [source packages](https://repo.msys2.org/msys/sources/). See `notices/msys-COPYING.txt`. |
| OpenSSL and GCC runtime | [OpenSSL 3.6.3 source](https://github.com/openssl/openssl/tree/openssl-3.6.3), [GCC 15.3 source](https://github.com/gcc-mirror/gcc/tree/releases/gcc-15.3.0). See the OpenSSL license, GPL and GCC runtime exception in `notices`. |
| Ollama 0.40.19 | [Ollama source](https://github.com/ollama/ollama/tree/v0.40.19). See `notices/ollama-LICENSE.txt` and the accompanying runtime licenses under `runtime/ollama/lib/ollama`. |
| Microsoft Edge WebView2 | The installer uses the Microsoft Evergreen bootstrapper when the runtime is missing. [Microsoft WebView2 distribution](https://learn.microsoft.com/microsoft-edge/webview2/concepts/distribution). |
| Microsoft Visual C++ runtime | Native applications load the app-local x64 CRT distributed with the pinned Windows runtime release. [Microsoft guidance for local deployment](https://learn.microsoft.com/cpp/windows/deployment-in-visual-cpp). |

The desktop interface uses Tauri, React, React Router, TanStack Query, Ant Design and Ant Design Icons. Their upstream license notices accompany this package. Links to the official [MiniCPM text](https://ollama.com/openbmb/minicpm5-2b) and [MiniCPM-V vision](https://ollama.com/openbmb/minicpm-v4.7) models identify the separate model distributions.

The installer uses a shortcut property helper adapted from the [Tauri NSIS shell helpers](https://github.com/tauri-apps/tauri/blob/dev/crates/tauri-bundler/src/bundle/windows/nsis/includes/shell.nsh), available under MIT or Apache 2.0.
