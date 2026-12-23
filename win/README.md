# NXNative Windows technical guide

New here? Start with [your first IPA on Windows](TUTORIAL.md) or the [Linux guide](LINUX.md).

The Windows builder runs the upstream packing script with Windows tools in place of its macOS build commands. It extracts the iPhoneOS SDK from an Xcode archive on Windows. The desktop Xcode app and a Mac are unnecessary for the standard build.

Verified on Windows 11 with LLVM 23.1.4, Metal Developer Tools for Windows 6.2 (`metal 32023.850`) and the iPhoneOS 27.1 SDK from `Xcode_27.1.xip`:

- **Shaders:** MSL shaders compile to `.metallib` via Apple's Metal Developer Tools for Windows (`air64-apple-ios*` and macOS).
- **Compile & link:** `win/compile_check.py` compiles and links all app sources with LLVM `clang` + `ld64.lld` (host, NVN-on-Metal 4, Vulkan/GL layers, spirv-cross, libvpx, dav1d, opus, iOS front end, `DmAchievementsUI.m`, and `Launcher.m`).
- **Unit tests:** `win/tests/test_win.py` covers toolchain discovery, `xcrun` argument mapping, `sitecustomize` shims (including AES ECB/CBC), `pack_ipa.py`, `extract_xip.py`, `mods.py` (including `RomFS.img` overlays), `sdk_auto_cuts.py`, shared object caching, GUI CLI args, Windows spawn shader pooling (`dmsh_win_pool.py`), Achievements catalogs/ABI parity, and upstream parity checks (hook signatures, `Launcher.m` `@_cdecl` exports, and `project.yml` `Info.plist` keys). Also run automatically on Windows and Ubuntu via `.github/workflows/win-tests.yml`.

## How each macOS step is replaced

| Upstream step (Mac) | Windows / Linux replacement | Where |
|---|---|---|
| `xcrun -sdk iphoneos/macosx metal`, `metallib` | Apple's **Metal Developer Tools for Windows** (`metal.exe`, `metallib.exe`; under Wine on Linux). `-mios-version-min=X` becomes `-target air64-apple-iosX`. | `win/xcrun.py` |
| `xcodegen` + `xcodebuild` (C, ObjC, asm, Swift) | **LLVM clang** (`-target arm64-apple-ios26.0 -isysroot iPhoneOS.sdk`), one compile per file, linked by **ld64.lld** via response filelist | `win/build_app.py` |
| `Launcher.swift`, `GameMenu.swift`, `PrewarmUpload.swift` (SwiftUI) | `win/ios/Launcher.m`: a UIKit port with the same C/ObjC contracts (`dm_show_launcher`, `dm_game_menu`, `dm_prewarm_upload_schedule`), so no Swift toolchain is needed | `win/ios/Launcher.m` |
| Darwin compiler-rt (`@available`) | `win/ios/compat_rt.c` (`__isPlatformVersionAtLeast` through `_availability_version_check`), used only when LLVM has no `libclang_rt.ios.a` | `win/ios/compat_rt.c` |
| `actool` asset catalog, `sips`, `plutil` | Loose PNG icons named in `CFBundleIcons` (Pillow), `plistlib` | `win/build_app.py` |
| `make -n -B dmhost` (source list) | `dm/host/Makefile` source rules reproduced and checked by `test_win.py` | `build_app.host_sources()` |
| `dmsh_xlate` / `nx_extract` apphosts (Mach-O) | Native Windows/Linux ReadyToRun builds under `win/build/tools/` (with `.sha_cache` and `dotnet dmsh_xlate.dll` fallback), stamped with the locked `--source-sha` | `win/build_ipa_windows.py`, `win/pyshim/sitecustomize.py` |
| `multiprocessing` `fork` pool in `dmsh_build.py` | Spawn-based worker pool + localhost TCP `shader_cache.Served` shim (keeps `DMSH_CHAIN` untouched) | `win/dmsh_win_pool.py` |
| CommonCrypto `CCCrypt` (`dm/tools/aes.py`) | Windows CNG (`bcrypt.dll`) on Windows; OpenSSL `libcrypto` (with `cryptography` fallback) on Linux — AES-128/192/256 ECB & CBC | `win/pyshim/sitecustomize.py` |
| Mac host decoder / GLSLC tool mode | Emulated ARM64 machine (`unicorn`) running the game's own Oodle/LZ5 decoder or `subsdk` GLSLC compiler | `win/arm64_emu.py`, `win/oodle_emu.py`, `win/glslc_emu.py` |
| Hand-registered SDK address-region cuts | Automatic pattern matcher for unregistered `sdk` builds | `win/sdk_auto_cuts.py` |
| `which`, `python3`, `ctypes.CDLL(None)`, `fcntl`, `os.pread` | Stdlib / Win32 shims in the subprocess boundary | `win/pyshim/sitecustomize.py` |
| Unix modes in the IPA (the executable's x bit) | `pack_ipa.py --exec`: on Windows, folders are packed as 755, the executable as 755, other files as 644 | `dm/ios/tools/pack_ipa.py` |
| iPhoneOS SDK from Xcode | `win/sdk/extract_xip.py` streams `Xcode_*.xip` (xar, pbzx, cpio) and writes only `iPhoneOS.sdk` | `win/sdk/extract_xip.py` |

These steps already run on Windows as they are: `nx_extract` (.NET, LibHac), the NSO rewriter (`patch_nso.py`), shader translation (`dmsh_xlate`), spirv-cross, reflection and tables (`dmsh_build.py`, `c1_guard.py`, `cb_extent.py`), LZHAM decompression (`dm/gfx/tools/lzham.py` compiled to a Windows DLL), and `pack_ipa.py`.

### External NVN shader libraries

The advanced **External NVN shaders** option leaves the large translated shader library out of the IPA and writes an app-ready image beside it:

`<game>.ipa.external/msl/b-<chain>.img`

Copy the generated `msl` folder into the app's Documents directory so it becomes `Documents/msl/b-<chain>.img`. On startup, the app detects that image and uses it in place of the bundled library; if it is absent, the bundled library remains the fallback. The image contains only files the app reads and retains the library stamp used by the existing compatibility checks. This reduces the IPA size, not the total storage required for the game. The external `.img` is a raw image and can take more device space than its compressed contribution to the IPA. This option currently supports NVN games, not capture builds.

### GUI, Mods, and Achievements

- **Desktop GUI (Windows)** — Double-click `Build-IPA-GUI.bat` in the repository root. The launcher supports Python 3.12+ with Tk while preferring 3.14. Use the library to save games and options, queue builds and inspect progress or stage logs. Open the tool status indicator to install dependencies or extract the SDK from `Xcode_*.xip`.
- **Game mods (`win/mods.py`):** Place Switch-style mods in a `mods/` folder beside your game files (or pass `--mods <dir>`): `mods/<name>/exefs/<build ID>.ips` or `*.pchtxt`, `mods/<name>/romfs/...`, or Atmosphere's `mods/atmosphere/contents/<title ID>/exefs|romfs`. Code patches become verified rewriter cuts (profile fixes take precedence on overlap); RomFS mods overlay directly onto `RomFS.img` (or folder RomFS via hard links) with stamp-based reuse.
- **Built-in Achievements (`dm/host/hle_achievements.c`, `dm/ios/Sources/DmAchievementsUI.m`):** Supports bundled (`dm/games/<title_id>/achievements.tsv` + `achievements_icons/`) and user-supplied (`Documents/achievements/<title_id>.tsv` + `icons/`) achievement sets with native toast banners, synthesized unlock chime, Steam-style rarity tiers, and an in-game Achievements viewer sheet. Three trigger modes are supported:
  - `hook[:<match_id>]` — automatic `OBS_ACHIEVEMENT` observation gates placed by `patch_nso.py` (currently GameMaker Studio 2 YYC scripts and Unity IL2CPP `AchievementData::OnAcquired` / `FlagInitStart`), with zero runtime code patching.
  - `mem:<cond>[ && ...]` — RetroAchievements-style per-frame guest memory watchers (`[delta:]<type>:<base>+<off>[->+<off2>...]<op><val>`).
  - `save:<cond>[ && ...]` — save-file watchers (`exists:`, `contains:`, or `<type>:<relpath>@<offset><op><val>`) checked on initial mount and every `nn::fs::Commit`.
  - Generate or validate catalogs and Steam icons with `python win/fetch_achievements.py --steam-app <appid> --title-id <title_id>` or `python win/fetch_achievements.py --validate`. Disable at runtime with `DM_ACHIEVEMENTS=0`.
- **Shared compile cache:** Game-independent C/assembly objects (`libvpx`, `dav1d`, `opus`, `spirv-cross`) and `host_msl_gen.h` are cached under `win/build/obj` and `win/build/host_msl` across games (pass `--clean-obj` to clear the shared object cache).
- **NVN shaders:** The [Windows shader workers](../docs/reference/packing.md#slow-nvn-shader-compilation-on-windows) use the matching SPIRV-Cross DLL from the Vulkan SDK when available. They default to one worker per logical CPU, up to 32. Set `DMSH_PROCS` to limit parallel compiles on a low-memory PC.
- **Metal compiler:** Windows shader builds reuse the installed compiler's arguments after verifying that a test shader produces identical bytes. To troubleshoot a compiler issue, set `NXW_METAL_CC1=0` to run the full driver on every shader.

### LÖVE games without the Mac host

Upstream gets Balatro's shaders by booting it in the Mac host with `DM_GL_CAPTURE`. `win/love_shaders.py` makes them offline instead:

1. It reads LÖVE's `wrap_GraphicsShader.lua`, which love-nx embeds in `main` as text.
2. It takes the GLSL blocks out of that file.
3. It assembles the same sources `love.graphics._shaderCodeToGLSL` would: the default shaders, plus one shader per `resources/shaders/*.fs`.

The four default shaders match the hashes in the profile's `gl_capture.tsv` byte for byte. On v0, the 31 game stages differ from the table only because v0's `.fs` files differ from 1.1.3's.

### Emulated host steps and what still needs a Mac

- **Supported offline via ARM64 emulation (`pip install unicorn`):**
  - Oodle / LZ5 archive decoding (`win/oodle_emu.py`) for Unreal paks, Trinity packs, PlatinumGames PKZ, DRAGON QUEST XI S, Pokémon Legends: Arceus / Z-A, and Bayonetta 3.
  - Offline GLSLC shader compilation (`win/glslc_emu.py`) for games whose GLSL sources can be fed to the game's `subsdk` GLSLC compiler.
- **Still requires a Mac host (or on-device shader capture):**
  - Games that generate shaders only by executing the full game at runtime without offline source extraction (e.g., runtime Vulkan capture such as Super Mario Galaxy, or dynamic runtime GLSLC capture such as Fire Emblem: Three Houses).

The detection rules are in `dm/games/profile_guess.py`. Most Switch titles (including Mario Wonder, Odyssey, Mario Kart 8 Deluxe, and Zelda BotW/TotK) do not require runtime host capture.

## Windows builder maintenance

The [walkthrough](TUTORIAL.md) covers setup, the queue, per-game options and storage. Local settings and the last 200 builds live in `%LOCALAPPDATA%\NXNative`. They include local paths. The update check sends GitHub the installed commit ID for a checkout or requests the fork's release list for an archive. It never uploads game paths or keys.

Install the pinned test dependencies with `py -3.14 -m pip install -r .github/requirements/win-tests.txt`, then run `py -3.14 -m unittest discover -s win/tests -v` for the builder tests. Run `py -3.14 scripts/benchmark_windows.py` with the Metal tools and SDK installed to time a cold host shader build, an unchanged run and a one-source edit. It verifies the edited header against a clean build in a temporary directory. For an entire game, compare the stage timings in History on the first and second builds with the same options. Keep the work folder between runs to reuse extractions and compiled shaders.

On the fork, enable GitHub Actions for the following workflows.

- **Test upstream for Windows** runs daily at 04:17 UTC or manually on main. It tests a merge of the upstream commit on Windows and Ubuntu, including a Windows native tool build. A passing merge goes to `sync/upstream-<sha>` for review. Resolve conflicts or workflow permission failures manually. The workflow leaves main unchanged.
- **[Windows release](https://github.com/chillsam0/NXNative-Windows/actions/workflows/windows-release.yml)** runs the Windows and Linux tests, packages the Windows ZIP and checks its SHA-256 checksum. Use **Run workflow** on `main` for a preview. This uploads a workflow artifact and leaves public releases alone.

### Publishing a Windows release

Push a new tag named `win-vMAJOR.MINOR.PATCH` to the Windows fork at the commit you want to ship. Only a tag push triggers publication. After verification, the workflow publishes the ZIP and checksum and marks the release as latest. The README follows the [latest release](https://github.com/chillsam0/NXNative-Windows/releases/latest) automatically.

If a tag push creates no run, try the preview on `main`. If GitHub returns HTTP 422 saying Actions is disabled despite enabled repository settings, record the UTC time and request ID for [GitHub Support](https://support.github.com/contact). See [GitHub’s Actions settings guide](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository).

For a local package, run `py -3.14 scripts/package_windows.py win-v2.0.1` with the intended tag. The ZIP and checksum go to `win/build/releases`. Apple tools, the SDK, installed dependencies and user settings are excluded.

## Prerequisites

Run `python win/doctor.py`. It lists what is missing and where to get it:

1. **Python 3.12+** (3.14 recommended) with `python -m pip install lz4 capstone fonttools pillow zbic "backports.zstd; python_version < '3.14'"` (plus `unicorn` for Oodle/LZ5/GLSLC emulation)
2. **.NET SDK 10** (x64)
3. **LLVM for Windows** 20 or later (`LLVM-*-win64.exe`; it includes `clang.exe` and `ld64.lld.exe`)
4. **Metal Developer Tools for Windows**, from developer.apple.com/download (free Apple ID)
5. **iPhoneOS 26+ SDK**: download `Xcode_26.x.xip` / `Xcode_27.x.xip` from developer.apple.com/download (free Apple ID), then run `python win/sdk/extract_xip.py Xcode_*.xip`. Copying `iPhoneOS.sdk` from a Mac also works.
6. **spirv-cross** and **zstd**, Windows builds (the Vulkan SDK has spirv-cross and glslangValidator; zstd has releases on GitHub)
7. Optional: `STD_FONT`, a TTF with broad Unicode coverage for the shared-font stand-in. The default is Windows' Arial.
8. For 32-bit ARM profiles, the builder compiles a native translator. With standalone LLVM and no Windows C development headers, install Zig locally with `python -m pip install --target win/build/tools/zig ziglang==0.15.2` or put `zig.exe` on PATH. The builder uses `zig cc` when available and otherwise uses Clang.

If a tool is not found automatically, set its path in `win/toolchain.json` (copy `win/toolchain.example.json`) or with `NXW_<KEY>` environment variables.

Licences: Apple's Xcode and SDK agreement covers how its SDK and tools may be used. Read it before you use them on non-Apple hardware.

## Build

```
python win/build_ipa_windows.py D:\Games\MarioWonder -k D:\keys\prod.keys
```

The options are the upstream script's (`-h`). Only `--platform ios` exists here. The IPA is unsigned, as upstream: sign it with your sideloading tool (Sideloadly on Windows, AltStore, SideStore, LiveContainer, …), with the Increased Memory Limit capability where the tool offers it.

### Notes on the tools

- **Metal Developer Tools for Windows 5.x and 6.x** ship one toolchain in `bin/` for every target, and the `-target` triple picks the OS. 4.x had separate `ios/` and `macos/` folders. `win/toolchain.py` finds either layout.
- **Xcode 27's `.xip`** is a sorted, deduplicated cpio (Metadata `xbs_sortcpio`). Only one entry of each hard-linked inode carries the bytes; the others hold a `NULLcanary` placeholder of the same size. `extract_xip.py` reads the archive twice: the first pass finds the entry that carries each inode's bytes, the second writes them to every SDK path. The extractor also resolves symlinks that point through other symlinks (`Headers → Versions/Current/Headers`).
- **Line endings:** the checkout must keep LF (see `.gitattributes`). The shader chain hashes source bytes, so a CRLF checkout breaks `dmsh_xlate --source-sha`.

## Ongoing validation notes

- **Windows Metal compiler version:** shader libraries come from Metal Developer Tools for Windows (`32023.850`; upstream locks Xcode's version). `own_compilers.py` accepts the Windows compiler and `probe_metal_tt` checks deployment-target support.
- **UIKit launcher parity (`Launcher.m`):** keep `win/ios/Launcher.m` aligned when upstream changes `Launcher.swift`, `GameMenu.swift`, or `PrewarmUpload.swift`, and verify new launcher flows (such as prewarm inbox upload and GitHub manifest downloads) on device.
- **Optional diagnostics:** the `rea` MCP (github.com/morluto/rea) helps compare a Windows-built Mach-O with a Mac-built one (load commands, sections, symbols) when debugging linker or signing issues.
