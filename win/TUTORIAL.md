# Your first IPA on Windows

An IPA is an app package for iPhone or iPad. NXNative Windows builds it on your PC. A sideloading tool signs it and installs it on your device.

[Setup](#setup) · [Apple tools](#apple-tools) · [Build](#build-your-game) · [Install](#install-on-your-device) · [Troubleshooting](#troubleshooting) · [Updating](#updating)

## Setup

1. Check the [PC and device requirements](../README.md#before-you-start) and look up your [game and update version](../dm/games/README.md#games). Open the game’s note to see which devices have been tested.
2. Open the [latest Windows release](https://github.com/chillsam0/NXNative-Windows/releases/latest). Under **Assets**, download the ZIP beginning with `NXNative-win-`. The `.sha256` file is a checksum.
3. Right-click the ZIP, choose **Extract All** and open the extracted folder. Keep your games in a separate location such as `C:\Games`.
4. Double-click **Setup-Windows.bat**. Review the WinGet prompt and press **Y** to install missing dependencies. If Windows requests a restart, run setup again afterward.

When automated setup finishes on a new PC, **Setup-Windows.bat** reports that automated setup is complete and reminds you to install the two Apple downloads before opening **Build-IPA-GUI.bat**. Complete the next section. If setup reports an error for another tool, read the failed step in the setup window.

## Apple tools

Sign in to [Apple Developer Downloads](https://developer.apple.com/download/all/) with your Apple Account. You need two downloads.

| Download | What to do on Windows |
| --- | --- |
| [Metal Developer Tools for Windows](https://developer.apple.com/download/all/?q=Metal%20Developer%20Tools%20for%20Windows) | Install the Windows package. It compiles the graphics shaders. |
| [Xcode 26 or 27](https://developer.apple.com/download/all/?q=Xcode) | Save the full `.xip` file. Leave it unopened. The builder extracts the iPhoneOS SDK from it. |

1. Double-click **Build-IPA-GUI.bat**. Click the tool status in the upper-right corner, which may say **2 tools missing**.
2. Click **Extract Xcode.xip…**, select your downloaded archive and let extraction finish. Follow progress under **Details**.
3. Open the tool status again and click **Re-check**. **All tools ready** means you can build. If you see `[MISS]`, follow the instruction under that tool. `[opt ]` marks an optional dependency.

## Build your game

![The Windows builder with All tools ready, the drop area, Browse for keys and the two package options](builder.png)

| Game files | What to select |
| --- | --- |
| Switch NSP or XCI | Put one base game, its update and any DLC together. Drop the files onto **Game files**, then click **Browse** to select your own `prod.keys`. |
| Switch 2 NUP | Drop a single `.nup` file onto **Game files**. Skip the keys picker. |
| Compressed NSZ or XCZ | Install the optional `nsz` tool first with `py -3.14 -m pip install nsz`. Select the files and your keys as for NSP or XCI. |

Keep **Single IPA** selected for your first build. Scroll down and click **Build IPA**. The first run extracts the game and compiles shaders, so it usually takes longer than a rebuild. **Details** shows the current step.

Click **Show in folder** when the build finishes. The `.ipa` is usually beside the game files. Keep the `<TitleID>_build` folder for faster rebuilds. If you received a `-capture.ipa`, follow [shader capture](#shader-capture) first.

## Install on your device

1. Connect the iPhone or iPad to your PC and open a sideloading tool that preserves the `com.apple.developer.kernel.increased-memory-limit` entitlement when **Increased Memory Limit** is On — **[Impactor](https://github.com/claration/impactor)** or **[AltStore Classic](https://altstore.io/) 2.2+** are recommended on Windows.
2. Select your device, load the finished `.ipa`, and follow the signer's installation prompts. Do **not** use Sideloadly when **Increased Memory Limit** is On — Sideloadly strips `increased-memory-limit`, which causes silent ~3.3 GB iOS Jetsam crashes in memory-heavy games.
3. If prompted on the device, enable **Developer Mode** in **Settings → Privacy & Security** and trust your signing account under **Settings → General → VPN & Device Management**.
4. Open the installed app and tap **Play**. For a split build, first [copy `RomFS.img` to your device](#large-games).

### Sideloader entitlement compatibility

| Sideloader | Preserves `increased-memory-limit` | Notes |
| --- | --- | --- |
| [Impactor](https://github.com/claration/impactor) | Yes | Recommended on Windows. Preserves the `increased-memory-limit` entitlement embedded by the builder. |
| [AltStore Classic](https://altstore.io/) 2.2+ | Yes | Preserves `increased-memory-limit` when signing. |
| SideStore / SideInstaller | Depends on App ID / version | Verify the capability is enabled for the App ID. |
| Sideloadly | **No** | Strips `com.apple.developer.kernel.increased-memory-limit`, causing ~3.3 GB Jetsam crashes in memory-heavy games. Only use when **Increased Memory Limit** is Off. |

## Troubleshooting

| What you see | First thing to try |
| --- | --- |
| Setup cannot find WinGet | Install or update **App Installer** in the Microsoft Store, then reopen setup. |
| A tool is still missing | Restart the builder. Open the tool status and click **Install missing** or **Re-check**. For custom paths, browse for the folder under **Tool paths** in the Toolchain dialog (saved to `%LOCALAPPDATA%\NXNative\toolchain.json`) or copy [toolchain.example.json](toolchain.example.json) to `win\toolchain.json`. |
| Build stopped | Open **History**, select the failed job and click **Show logs**. Check the first `[RED]` line. Stage logs are in `<TitleID>_build\logs\`. |
| A game version warning | Compare your installed update with the [games table](../dm/games/README.md#games). Untested builds may miss fixes. |
| The IPA is too big to install | Rebuild with [App + RomFS.img](#large-games). |
| The app closes on launch or crashes around ~3.3 GB | In **Files → On My iPhone/iPad → the game**, check `log.txt` and `log.prev.txt`. Make sure you signed with **Impactor** or **AltStore Classic 2.2+** (not Sideloadly, which strips `increased-memory-limit`). Try a build with mods disabled. |

Still stuck? [Report a Windows problem](https://github.com/chillsam0/NXNative-Windows/issues/new/choose) with your version and the relevant error. Remove personal paths. Never upload keys, games, extracted data or IPAs.

## Updating

Click **Updates** in the navigation bar to open the Updates dialog (or let startup checks notify you). A packaged Windows release checks for a newer stable `win-v*` version and can download, verify SHA-256, and update itself in place. A Git checkout or read-only install folder checks for updates and lets you open GitHub in your browser instead. GitHub source ZIP downloads without version metadata (`win/VERSION` or `.git`) do not show an **Update available** badge on startup; open the Updates dialog to check manually.

1. When **Update available** appears in the upper-right corner, click it and confirm **Install Windows update** (finish any active build, queue, or setup task first).
2. The builder downloads `NXNative-<tag>.zip` and its `.sha256` checksum over HTTPS, verifies the SHA-256 digest before extracting, stages the new release, migrates any legacy `win\sdk\out` or `win\toolchain.json` into `%LOCALAPPDATA%\NXNative`, swaps the files after closing, and relaunches **Build-IPA-GUI.bat**. If a file is locked during the swap, the previous release is restored automatically.
3. Your extracted iPhoneOS SDK (`%LOCALAPPDATA%\NXNative\sdk`), tool paths (`%LOCALAPPDATA%\NXNative\toolchain.json`), library, and preferences live in `%LOCALAPPDATA%\NXNative` and persist across updates without re-extracting Xcode. Leave game folders in place so saved paths still work.

<details>
<summary>Manual ZIP update (fallback)</summary>

If you prefer to update manually or installed into a read-only folder:

1. Download the [latest Windows ZIP](https://github.com/chillsam0/NXNative-Windows/releases/latest). To check its integrity, run `Get-FileHash .\NXNative-win-v2.0.1.zip` in PowerShell with your ZIP’s filename and compare it with the matching `.sha256` asset.
2. Close the builder, extract the new ZIP into a fresh folder, and run **Setup-Windows.bat** if new dependencies were added.
3. Open **Build-IPA-GUI.bat** in the new folder. Any SDK in `%LOCALAPPDATA%\NXNative\sdk` and tool overrides in `%LOCALAPPDATA%\NXNative\toolchain.json` are detected automatically.

</details>

## Library and batch builds

1. Select one game and its updates. In **Customize & features**, choose the language, icon, mods folder and whether to enable mods and achievements. Use **Save to library** or **Add to queue**. **New game** clears the game-specific choices. The keys path is shared.
2. Open **Library** to search by name or title ID, see the version and build status, and load saved options. The cover comes from a custom icon, an extracted icon or a local `cover.jpg`, `cover.png` or `icon.jpg`. Ctrl-click multiple games and click **Add to queue** to batch them.
3. Open **Queue** and choose **Run queue**. Each job keeps the options it had when added. Remove and add it again to change them. Missing inputs pause the queue. Failed builds and capture IPAs are recorded before the next game starts. **Pause after current** finishes the active job. Cancelling stops it and leaves the remaining jobs waiting.
4. **History** shows results, the slowest stages, and shortcuts to the IPA and logs. Estimated time remaining uses up to three recent successful builds of the same selection.
5. **Cache** lists disposable compiler files by size. Select groups and confirm to reclaim space. Extracted game files, IPAs, saves and SDKs stay in place.

## Large games

Choose **App + RomFS.img** in the **Package** section (or pass `--romfs separate` on the command line), then rebuild. You get a small IPA plus a separate `RomFS.img` (or `RomFS.mods.img` when RomFS mods are enabled) inside `<TitleID>_build\extract\<version>\`.

When the build finishes, the result card shows both paths and an **Open RomFS folder** button that selects the image in Windows Explorer.

1. Sideload the small IPA using an entitlement-preserving signer (**Impactor** or **AltStore Classic 2.2+**) and launch the app. The **Game data needed** screen shows the expected game title, version, and `romfs.img` size.
2. Provide the image as `Documents/romfs.img` using either option:
   - **Import from Files:** Save the image on your device or external storage, tap **Import RomFS image**, and select `RomFS.img` (or `RomFS.mods.img`). The app validates the file, copies it into `Documents/romfs.img` with a progress bar, and launches automatically when the copy completes.
   - **Copy from Windows via Apple Devices:** Use **Apple Devices → Files** on Windows to copy the image into the app’s `Documents` folder as `romfs.img` (or copy it into **On My iPhone/iPad → \<your app\>** in Files). `Documents/romfs.img` matching is case-insensitive (`RomFS.img` works as-is); if you built with RomFS mods (`RomFS.mods.img`), rename the copied file to `romfs.img` inside `Documents`. Tap **Check again** or switch back to the app—it detects `romfs.img` and launches in the same session without restarting.
3. The app checks `romfs.id` against `Documents/romfs.img` on launch, so you only need to provide `romfs.img` again when the game version or RomFS mods change.

## Shader capture

Some games generate graphics shaders while running. If the builder creates a capture IPA, follow its on-screen instructions.

1. Sideload the `-capture.ipa` and let it run to the title screen. The screen may stay blank during capture.
2. Open the capture app’s folder in **Files**. Copy `glslc_capture` or `vk_capture` to the Windows folder named in the builder.
3. Click **Build IPA** again to make the playable package.

## Customize & features

<details>
<summary>Mods and achievements</summary>

In **Customize & features**, select a mods folder or let the builder find `mods` beside your game. Use **Apply mods** and **Enable achievements** to set your preferences. **View catalog** shows bundled achievements when available. Choose **Save to library** to keep those settings.

Windows builds support standard emulator (Yuzu/Ryujinx/Eden) and Atmosphère mod layouts. Create a `mods` folder next to your game files, with one subfolder per mod:

```text
C:\Games\TotK\
  mods\
    ModName\
      exefs\<build ID>.ips   or   exefs\name.pchtxt       <- code patches
      romfs\...                                           <- replacement files
```

- **Code patches (`.ips`, `.pchtxt`)** are applied through the nxnative rewriter just like built-in patches. Only patches matching your game build ID are applied; mismatches are skipped with a log message. (For TotK 1.4.3, the `main` build ID is `277178b7dba1b6d4…`.) Patches that conflict with official profile fixes are also skipped.
- **`romfs` files** are overlaid into `RomFS.mods.img` without modifying the original `RomFS.img`.
- Match your mods to your exact game version (e.g., 1.4.2 mods will not work on 1.4.3).
- After adding or removing mods, rebuild and reinstall the IPA. If a mod modifies `romfs` in a split build, also re-copy `RomFS.mods.img` to `Documents/romfs.img` (renamed to `romfs.img`).

</details>

<details>
<summary>Large-game example · Tears of the Kingdom</summary>

- **Version:** Use **1.4.3** (update `v720896`). Place the base XCI/NSP and the 1.4.3 update NSP in the same folder. The official profile targets 1.4.3; other versions do not receive the 60 fps and render scale patches.
- **Split mode (`App + RomFS.img` / `--romfs separate`) is strongly recommended.** Game data is ~17 GB, so a single monolithic IPA takes a very long time to sign and install. Copy the resulting `RomFS.img` to `Documents/romfs.img`.
- **Free space on device:** At least ~25 GB (game data plus shader cache and saves).
- **Memory:** TotK uses up to 5 GB of game memory. Keep **Increased Memory Limit** On in the builder and install with **[Impactor](https://github.com/claration/impactor)** or **AltStore Classic 2.2+** — do **not** use Sideloadly, which strips `com.apple.developer.kernel.increased-memory-limit` and triggers silent ~3.3 GB Jetsam crashes. Upstream tested TotK on iPhone 17 Pro Max and iPad Pro M2; devices with 6 GB RAM or chips without hardware BC textures (A16 and older) may still be terminated by iOS under memory pressure.
- **Slow first launch:** "Preparing shaders" on first launch is normal—wait for it to complete without closing the app.
- **Experimental on A14–A16.** Rebuild the IPA with the updated builder. The app automatically converts BC color textures to ASTC 4×4 on devices without native BC support. No switch or separate download is needed. Look for `BC texture conversion active` in `Documents/log.txt`. Conversion is lossy and may increase loading time and memory use. A game can still exceed the phone's memory limit.
- **If it crashes:** Retrieve `log.txt` and `log.prev.txt` from Files → *On My iPhone/iPad* → the TotK app folder.

</details>

<details>
<summary>PowerShell setup and command-line builds</summary>

Open PowerShell in the extracted folder. With Python 3.14 installed, preview the setup commands before applying them.

```powershell
py -3.14 scripts/setup_windows.py --arm32
py -3.14 scripts/setup_windows.py --arm32 --apply
```

Install the Apple tools as described [above](#apple-tools). Substitute your own paths in these commands.

```powershell
py -3.14 win/sdk/extract_xip.py "C:\Downloads\Xcode_27.1.xip"
py -3.14 win/doctor.py
py -3.14 win/build_ipa_windows.py "C:\Games\Example" -k "C:\Keys\prod.keys"
```

| Option | Description |
|---|---|
| `-o D:\out\Game.ipa` | Custom output path for the IPA |
| `--app-name "Name"` | App name shown on the Home Screen |
| `-l ja` | Game language |
| `--no-show-fps` | Disable the FPS overlay |
| `--romfs separate` | Small IPA plus a separate `RomFS.img` (copy to `Documents/romfs.img`) |

See the [technical guide](README.md#prerequisites) for individual dependencies and custom tool paths.

</details>
