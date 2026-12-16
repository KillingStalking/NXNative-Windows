# Your first IPA on Windows

An IPA is an app package for iPhone or iPad. NXNative Windows builds it on your PC. A sideloading tool signs it and installs it on your device.

[Setup](#setup) · [Apple tools](#apple-tools) · [Build](#build-your-game) · [Install](#install-on-your-device) · [Troubleshooting](#troubleshooting) · [Updating](#updating)

## Setup

1. Check the [PC and device requirements](../README.md#before-you-start) and look up your [game and update version](../dm/games/README.md#games). Open the game’s note to see which devices have been tested.
2. Open the [latest Windows release](https://github.com/chillsam0/NXNative-Windows/releases/latest). Under **Assets**, download the ZIP beginning with `NXNative-win-`. The `.sha256` file is a checksum.
3. Right-click the ZIP, choose **Extract All** and open the extracted folder. Keep your games in a separate location such as `C:\Games`.
4. Double-click **Setup-Windows.bat**. Review the WinGet prompt and press **Y** to install missing dependencies. If Windows requests a restart, run setup again afterward.

**Setup stopped at the Apple downloads?** That’s expected on a new PC. Complete the next section. If a different tool failed, read the first error in the setup window.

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

1. Connect the iPhone or iPad to your PC. Open a sideloading tool such as [Sideloadly](https://sideloadly.io/) and select your device.
2. Drag the finished `.ipa` into Sideloadly. Enable **Increased Memory Limit** if available and follow its signing and installation prompts.
3. If prompted on the device, enable **Developer Mode** in **Settings → Privacy & Security** and trust your signing account under **Settings → General → VPN & Device Management**.
4. Open the installed app and tap **Play**. For a split build, first [transfer the data folder](#large-games).

## Troubleshooting

| What you see | First thing to try |
| --- | --- |
| Setup cannot find WinGet | Install or update **App Installer** in the Microsoft Store, then reopen setup. |
| A tool is still missing | Restart the builder. Open the tool status and click **Install missing** or **Re-check**. For custom paths, browse for the folder under **Tool paths** in the Toolchain dialog (saved to `%LOCALAPPDATA%\NXNative\toolchain.json`) or copy [toolchain.example.json](toolchain.example.json) to `win\toolchain.json`. |
| Build stopped | Open **History**, select the failed job and click **Show logs**. Check the first `[RED]` line. Stage logs are in `<TitleID>_build\logs\`. |
| A game version warning | Compare your installed update with the [games table](../dm/games/README.md#games). Untested builds may miss fixes. |
| The IPA is too big to install | Rebuild with [App + data folder](#large-games). |
| The app closes on launch | In **Files → On My iPhone/iPad → the game**, check `log.txt` and `log.prev.txt`. Try a build with mods disabled. |

Still stuck? [Report a Windows problem](https://github.com/chillsam0/NXNative-Windows/issues/new/choose) with your version and the relevant error. Remove personal paths. Never upload keys, games, extracted data or IPAs.

## Updating

**Updates** checks the Windows fork at startup and on demand. A packaged Windows release checks for a newer stable `win-v*` version and can update itself in place. A Git checkout or read-only install folder checks for updates and offers to open GitHub in your browser instead.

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

1. Select one game and its updates. In **Advanced options**, choose the language, icon, mods folder and whether to enable mods and achievements. Use **Save to library** or **Add to queue**. **New game** clears the game-specific choices. The keys path is shared.
2. Open **Library** to search by name or title ID, see the version and build status, and load saved options. The cover comes from a custom icon, an extracted icon or a local `cover.jpg`, `cover.png` or `icon.jpg`. Ctrl-click multiple games and click **Add to queue** to batch them.
3. Open **Queue** and choose **Run queue**. Each job keeps the options it had when added. Remove and add it again to change them. Missing inputs pause the queue. Failed builds and capture IPAs are recorded before the next game starts. **Pause after current** finishes the active job. Cancelling stops it and leaves the remaining jobs waiting.
4. **History** shows results, the slowest stages, and shortcuts to the IPA and logs. Estimated time remaining uses up to three recent successful builds of the same selection.
5. **Cache** lists disposable compiler files by size. Select groups and confirm to reclaim space. Extracted game files, IPAs, saves and SDKs stay in place.

## Large games

Choose **App + data folder** in the **Package** section, then rebuild. You get a small IPA and a separate `<GameName>-data` folder.

1. Sideload the small IPA and launch the app once. The **Game data needed** screen shows the expected folder.
2. Use **Apple Devices → Files** on Windows to copy the entire data folder into the app’s Documents. You can also copy the folder into the app’s directory under **On My iPhone/iPad** in Files.
3. Tap **Check again** after the transfer. When the data is found, close the app and reopen it.

<details>
<summary>Transfer as a ZIP instead</summary>

Create an uncompressed ZIP of the data folder with 7-Zip’s **Store** setting. Transfer it to your device and tap **Import ZIP…** on the **Game data needed** screen. Allow room for both the ZIP and its extracted contents. After the import finishes, close and reopen the app.

</details>

## Shader capture

Some games generate graphics shaders while running. If the builder creates a capture IPA, follow its on-screen instructions.

1. Sideload the `-capture.ipa` and let it run to the title screen. The screen may stay blank during capture.
2. Open the capture app’s folder in **Files**. Copy `glslc_capture` or `vk_capture` to the Windows folder named in the builder.
3. Click **Build IPA** again to make the playable package.

## Advanced options

<details>
<summary>Mods and achievements</summary>

In **Advanced options**, select a mods folder or let the builder find `mods` beside your game. Use **Apply mods** and **Enable achievements** to set your preferences. **View catalog** shows bundled achievements when available. Choose **Save to library** to keep those settings.

Windows builds support standard emulator (Yuzu/Ryujinx/Eden) and Atmosphère mod layouts. Create a `mods` folder next to your game files, with one subfolder per mod:

```text
C:\Games\TotK\
  mods\
    ModName\
      exefs\<build ID>.ips   or   exefs\name.pchtxt       <- code patches
      romfs\...                                           <- replacement files
```

- **Code patches (`.ips`, `.pchtxt`)** are applied through the nxnative rewriter just like built-in patches. Only patches matching your game build ID are applied; mismatches are skipped with a log message. (For TotK 1.4.3, the `main` build ID is `277178b7dba1b6d4…`.) Patches that conflict with official profile fixes are also skipped.
- **`romfs` files** override the original game files in the data folder via hard links (no extra disk space).
- Match your mods to your exact game version (e.g., 1.4.2 mods will not work on 1.4.3).
- After adding or removing mods, rebuild and reinstall the IPA. If a mod modifies `romfs`, also re-copy the data folder or ZIP.

</details>

<details>
<summary>Large-game example · Tears of the Kingdom</summary>

- **Version:** Use **1.4.3** (update `v720896`). Place the base XCI/NSP and the 1.4.3 update NSP in the same folder. The official profile targets 1.4.3; other versions do not receive the 60 fps and render scale patches.
- **Split mode is strongly recommended.** Game data is ~17 GB, so a single monolithic IPA takes a very long time to sign and install.
- **Free space on device:** At least ~25 GB (game data plus shader cache and saves).
- **Memory:** TotK uses up to 5 GB of game memory. Enable **Increased Memory Limit** in Sideloadly. Upstream tested TotK on iPhone 17 Pro Max and iPad Pro M2; devices with 6 GB RAM or chips without hardware BC textures (A16 and older) may still be terminated by iOS under memory pressure.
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
| `--romfs separate` | Small IPA plus a separate data folder |

See the [technical guide](README.md#prerequisites) for individual dependencies and custom tool paths.

</details>
