# NXNative Windows

Turn your own Nintendo Switch and Switch 2 games into iPhone and iPad apps on a Windows PC. Save settings for each game, queue several builds and reuse compiled shaders on the next run. No Mac required.

**[Download for Windows](https://github.com/chillsam0/NXNative-Windows/releases/latest)** &nbsp; · &nbsp; [Setup guide](win/TUTORIAL.md) &nbsp; · &nbsp; [Game compatibility](dm/games/README.md#games) &nbsp; · &nbsp; [Troubleshooting](win/TUTORIAL.md#troubleshooting)

## Before you start

- **PC** — 64-bit Windows 10 or 11 with WinGet. Allow roughly twice the size of your game plus 10 GB of free space, and room for the Apple downloads.
- **Device** — iOS or iPadOS 26 or later. An A17 Pro or newer iPhone or an M1 or newer iPad is recommended.
- **Experimental on A14–A16** — IPAs built from this source automatically convert BC color textures to ASTC. Rebuild the IPA to try it. Conversion uses extra memory and may affect image quality. Gameplay on these devices is still unverified.
- **Files** — Your own game and `prod.keys` for NSP or XCI files. A Switch 2 NUP already contains the game data and needs no keys.

## How to play

1. **Open the [latest Windows release](https://github.com/chillsam0/NXNative-Windows/releases/latest)** and click **Download the Windows ZIP**. Right-click the ZIP, choose **Extract All** and open the folder containing `Setup-Windows.bat`.
2. **Set up the tools.** Run `Setup-Windows.bat`. If setup reports missing Apple tools, [install Metal and extract the iPhone SDK](win/TUTORIAL.md#apple-tools).
3. **Choose one game.** Open `Build-IPA-GUI.bat`. Once you see **All tools ready**, drop in the base game and its update or DLC, then browse for your keys. For Switch 2, drop in one `.nup` file.
4. **Click Build IPA.** Start with **Single IPA**. Click **Show in folder** to find the unsigned app package, then [sign and install it](win/TUTORIAL.md#install-on-your-device) on your iPhone or iPad.

## After your first build

| I want to… | Where to go |
| --- | --- |
| Save settings, manage mods or build several games | [Library and queue](win/TUTORIAL.md#library-and-batch-builds) |
| Install a game that’s too big for one IPA | [App + RomFS.img](win/TUTORIAL.md#large-games) |
| Fix a failed build or a capture IPA | [Troubleshooting](win/TUTORIAL.md#troubleshooting) · [Report a problem](https://github.com/chillsam0/NXNative-Windows/issues/new/choose) |
| Get a newer version and keep my library | [Updating](win/TUTORIAL.md#updating) |

## Games

Check the [tested versions and game notes](dm/games/README.md#games) before a long build. Some titles have only been tested on Mac. Device results vary by game and update.

<details>
<summary>Switch 2 games tested on Mac</summary>

- [Animal Crossing: New Horizons – Nintendo Switch 2 Edition](dm/games/04006F8002326000/README.md)
- [Bravely Default Flying Fairy HD Remaster](dm/games/0400DC401FCE6000/README.md)
- [Cyberpunk 2077](dm/games/0400DDB020648000/README.md)
- [DELTARUNE](dm/games/0400303021AAC000/README.md)
- [Devil May Cry 5](dm/games/0400CA902660C000/README.md)
- [Donkey Kong Bananza](dm/games/040074A01BF12000/README.md)
- [EA SPORTS FC 26](dm/games/0400C460219B2000/README.md)
- [eFootball Kick-Off!](dm/games/0400984020BE8000/README.md)
- [ELDEN RING Tarnished Edition](dm/games/0400F5802371E000/README.md)
- [Fast Fusion](dm/games/040041E0212AE000/README.md)
- [FINAL FANTASY VII REBIRTH](dm/games/04008BE0262BC000/README.md) — opening and Sector 0 tested with the Mac development build
- [FINAL FANTASY VII REMAKE INTERGRADE](dm/games/040093D0233B0000/README.md)
- [Fire Emblem Fortune's Weave](dm/games/04007EF01F8AE000/README.md) — up to 120 fps
- [Hades II – Nintendo Switch 2 Edition](dm/games/0400A00019DE0000/README.md)
- [Harvest Moon: Echoes of Teradea – Nintendo Switch 2 Edition](dm/games/0400839022642001/README.md)
- [HITMAN World of Assassination – Signature Edition](dm/games/04006CC0223D2000/README.md)
- [Hogwarts Legacy](dm/games/04009570209F8000/README.md)
- [Hollow Knight: Silksong – Nintendo Switch 2 Edition](dm/games/040013C00E930000/README.md)
- [Hyrule Warriors: Age of Imprisonment](dm/games/04003F40232DE000/README.md)
- [Kirby Air Riders](dm/games/040077201BE50000/README.md)
- [Kirby and the Forgotten Land – Nintendo Switch 2 Edition + Star-Crossed World](dm/games/04004D300C5AE001/README.md)
- [Kunitsu-Gami: Path of the Goddess](dm/games/04000470212CE000/README.md)
- [Lies of P: Complete Edition](dm/games/0400F0E024D46000/README.md)
- [Mario Kart 8 Deluxe](dm/games/0400152000022000/README.md)
- [Mario Kart World](dm/games/0400C3F00006E000/README.md)
- [Mario Tennis Fever](dm/games/0400D4201C6EA000/README.md)
- [Metroid Prime 4: Beyond – Nintendo Switch 2 Edition](dm/games/040019A01E2F2001/README.md)
- [Mewgenics](dm/games/04009B802881A000/README.md)
- [Mina the Hollower – Nintendo Switch 2 Edition](dm/games/0400DCD01F306000/README.md) — up to 120 fps
- [MONSTER HUNTER STORIES 3: TWISTED REFLECTION](dm/games/0400D1E0237CC000/README.md)
- [Nintendo Switch 2 Welcome Tour](dm/games/040057C02159A000/README.md)
- [Nintendo Switch Sports Resort](dm/games/04008E001F098000/README.md)
- [Orbitals](dm/games/040032B023CA4000/README.md) — two players: a controller for player 2
- [Overcooked! 2 – Nintendo Switch 2 Edition](dm/games/04006FD0080B2001/README.md)
- [Persona 3 Reload](dm/games/040091C0232EE000/README.md)
- [Pikmin 4 – Nintendo Switch 2 Edition](dm/games/0400B7C00933A000/README.md)
- [Pokémon Legends: Z-A – Nintendo Switch 2 Edition](dm/games/0400F43008C44001/README.md)
- [Pokémon Pokopia](dm/games/0400A3A01EE4C000/README.md)
- [Pokémon Scarlet – Nintendo Switch 2 Edition](dm/games/0400A3D008C5C000/README.md)
- [PRAGMATA](dm/games/0400C76024710000/README.md)
- [Red Dead Redemption: Nintendo Switch 2 Edition](dm/games/040000B0196AA000/README.md)
- [Resident Evil 4](dm/games/0400569027BF4000/README.md)
- [Resident Evil 7 Biohazard Gold Edition](dm/games/0400101024F7A000/README.md)
- [Resident Evil Requiem](dm/games/0400A58024718000/README.md)
- [Resident Evil Village Gold Edition](dm/games/0400B78024F7E000/README.md)
- [Splatoon Raiders](dm/games/0400380020056000/README.md)
- [Star Fox](dm/games/0400E88025B1A000/README.md)
- [Star Wars Outlaws](dm/games/0400FED0215A4000/README.md)
- [Stellar Blade Complete Edition](dm/games/0400341027E14000/README.md)
- [Super Mario Bros. Wonder – Nintendo Switch 2 Edition + Meetup in Bellabel Park](dm/games/040015100B514001/README.md)
- [Super Mario Odyssey](dm/games/0400000000010000/README.md)
- [Super Mario Party Jamboree – Nintendo Switch 2 Edition + Jamboree TV](dm/games/0400965017338001/README.md)
- [The Adventures of Elliot: The Millennium Tales](dm/games/0400B6302227E000/README.md)
- [The Elder Scrolls IV: Oblivion Remastered](dm/games/0400A71024D16000/README.md)
- [The Elder Scrolls V: Skyrim Anniversary Edition](dm/games/04008C6024BB4000/README.md)
- [The Legend of Zelda: Breath of the Wild – Nintendo Switch 2 Edition](dm/games/04007EF00011E001/README.md)
- [The Legend of Zelda: Ocarina of Time](dm/games/0400486024DEC000/README.md)
- [The Legend of Zelda: Tears of the Kingdom – Nintendo Switch 2 Edition](dm/games/0400F2C0115B6001/README.md)
- [The Witcher 3: Wild Hunt – Nintendo Switch 2 Edition](dm/games/040012F028BC2000/README.md)
- [Xenoblade Chronicles: Definitive Edition – Nintendo Switch 2 Edition](dm/games/0400FF500E34A001/README.md)
- [Xenoblade Chronicles 2 – Nintendo Switch 2 Edition](dm/games/0400E95004038001/README.md)
- [Xenoblade Chronicles 3 – Nintendo Switch 2 Edition](dm/games/040074F013262001/README.md)
- [Xenoblade Chronicles X: Definitive Edition – Nintendo Switch 2 Edition](dm/games/0400453019AA8001/README.md)
- [Yakuza 0 Director's Cut](dm/games/0400BBB020FF0000/README.md)
- [Yoshi and the Mysterious Book](dm/games/0400245021D2C000/README.md)

</details>

## About this fork

NXNative Windows builds on [seedds/nxnative](https://github.com/seedds/nxnative). The PC builds the app. Your Apple device runs the game’s code and renders graphics with Metal. Packaged iOS apps for NVN games share new pipelines automatically and can download updated community lists from settings ([Prewarm contributions](docs/settings.md#prewarm-contributions)). [Compare with upstream](https://github.com/chillsam0/NXNative-Windows/compare/main...seedds:main) to see changes awaiting integration.

[Windows internals](win/README.md) · [Linux guide](win/LINUX.md) · [Mac guide and community apps](https://github.com/seedds/nxnative#how-to-play) · [Contributing](CONTRIBUTING.md) · [MIT license](LICENSE)

<details>
<summary>Acknowledgements and third-party licenses</summary>

- **[d2r-mobile](https://github.com/jhaizhou-ops/d2r-mobile)** (MIT) developed this native-execution approach, for Diablo II: Resurrected. nxnative started as a copy of its generic parts: the NSO rewriter, the host that stands in for Horizon, the NVN-on-Metal layer and the iOS app shell. Fixes go both ways.
- **Ryujinx** (MIT): its shader translator (`Ryujinx.Graphics.Shader`, `Ryujinx.Common` and `Spv.Generator` 1.3.2, in `dm/third_party/ryujinx` with a few fixes listed in [its README](dm/third_party/ryujinx/README.md)) turns the games' shaders into SPIR-V. Its emulation of the kernel and system services is also a reference when the host's behaviour is in doubt.
- **[Atmosphère](https://github.com/Atmosphere-NX/Atmosphere)**: its kernel, mesosphère, is the reference for Horizon's synchronization semantics (address arbiter, condition variables).
- **[LibHac](https://github.com/Thealexbarney/LibHac)**: reads NSPs and layers updates over the base game in `dm/tools/nx_extract`.
- **[SPIRV-Cross](https://github.com/KhronosGroup/SPIRV-Cross)**: SPIR-V to Metal Shading Language.
- **[glslang](https://github.com/KhronosGroup/glslang)** compiles the GLSL of OpenGL games to SPIR-V for it.
- **[MacNativeGames](https://github.com/ly05010419/MacNativeGames)** (MIT): the GPU widening of 8-bit indices and in-pass clears in `dm/gfx/nvn/nvn_mtl.m`, and the visibility-counter lowering in the shader translator.

Third-party code retains its [original licenses](dm/third_party/README.md).

</details>

This independent project is unaffiliated with Nintendo or any game publisher. No games, keys or Apple SDKs are included.
