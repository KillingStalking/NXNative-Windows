# Contributing to NXNative Windows

Use this fork for the Windows builder, setup tools and Windows-specific packaging. For changes to the shared engine, see the [upstream contribution guide](https://github.com/seedds/nxnative/blob/main/CONTRIBUTING.md).

## Reporting a problem

Check the [troubleshooting guide](win/TUTORIAL.md#troubleshooting), then use the [issue forms](https://github.com/chillsam0/NXNative-Windows/issues/new/choose). Include your Windows version, release or commit, the steps you took and the first error. For a build failure, use **History → Show logs**. For a crash on a device, check `log.txt` under the app’s name in Files ([Playing](docs/playing.md)).

For upstream macOS/iOS diagnostics, `python3 scripts/bug_report.py <title ID | path to the .app | NSP folder>` collects the game, commit, shader chain version, device, settings, active mods, logs, and recent crash reports into one zip to attach (add `--ios-log log.txt` for an iPhone log). It reads only text logs and settings, never game files or keys; it writes your home folder as `~` and drops lines that look like key material. Look at the zip before you attach it.

## Never game files or keys

Never commit or attach game files, keys, title keys or anything extracted from a game: RomFS, code modules, shaders, dumps. Game files and their extractions stay in the game's NSP folder ([AGENTS.md](AGENTS.md)). Logs, screenshots, title IDs, build IDs and offsets are fine.

## Before you start

Work from this fork’s main branch. Install the local git hooks once with `pre-commit install --hook-type pre-commit --hook-type pre-push`, and run `pre-commit run --all-files` to verify a checkout. For Windows changes, run `py -3.14 -m unittest discover -s win/tests -v` from the repository root. See the [technical guide](win/README.md#prerequisites) for build dependencies.

- Read [AGENTS.md](AGENTS.md): it lists where to start for each kind of task, and the rules for profiles, per-build knowledge and the shader translation chain.
- A crash, a hang or a wrong picture: search the [symptom index](docs/agents/symptoms.md) for the text in the log first.
- Another game: run `scripts/build_ipa_from_nsp.py` on its NSP folder and follow [Port another game](docs/development.md#port-another-game).
- Prefer a fix that holds for every game to a game-specific rule, and fix a bug at its cause ([AGENTS.md](AGENTS.md)).

## A pull request

- **One change per PR, off `main`.** Rebase on `main` rather than merging it in.
- **Commits.** Each commit message says what changed and why, in plain English sentences, as the history does: the symptom, the cause, the fix, and what was measured or checked.
- **Front ends.** A change a front end has to act on takes a `Front-ends:` line in the commit message and the PR text, unless git already shows it ([Following main](docs/frontends.md#following-main)). A change that makes the host read saves or other kept data differently also carries the old form forward.
- **Where findings go.** A fact about one game goes in its note (`dm/games/<id>/README.md`). A general mechanism gets an entry in `docs/reference/<subsystem>.md` (Symptom, Cause, Fix, Found on), followed by `python3 dm/tools/docs_symptoms.py`. A new game takes its profile, its note and its row in the games table ([dm/games/README.md](dm/games/README.md)).
- **The README games list.** Keep README text-only. After Mac gameplay testing, add a Switch 2 game to its list with a link to the game's note. Every supported game, including original Switch games, belongs in the [full games table](dm/games/README.md#games). Record tested builds, devices, IPA sizes and remaining limitations in the game's note.
- **The shader chain.** After changing one of its tools, run `python3 dm/gfx/tools/dmsh_chain.py --header` and commit `dm/gfx/nvn/dmsh_chain.h` with the change. Every game's shaders are then rebuilt, so say which games you checked.
- **Tests.** CI runs the host tests, the CPU-only graphics tests, the tool tests and the builds ([Continuous integration](docs/development.md#continuous-integration)). GitHub's runners have no Metal 4, so run the GPU tests on an Apple-silicon Mac: `make -C dm/gfx/tests GAME=<id> run`.
- **The PR text.** Fill in the template: what and why, what was checked (tests, games, devices), and which docs changed.

## Large changes and other platforms

- **Agree on the scope first.** Open an issue before writing a change that adds a platform or device class, adds a second implementation of an existing path (for example a rendering path for GPUs without Metal 4), or runs to more than about 1,000 lines. A large PR built on an older `main` can rarely be reviewed or merged, however well it was tested.
- **One concern per PR.** A new front end, a platform baseline and one game's fixes are separate PRs, each on current `main`.
- Check the [device requirements](README.md#before-you-start) before proposing a change to the minimum supported device or OS.

## Graphical front ends

The [Windows builder](win/gui.pyw) uses JSON progress events from the packing script. Keep the command line and GUI consistent when adding new options. For changes to shared events and game settings, see [Front ends](docs/frontends.md) and [Settings](docs/settings.md).

## How changes get in

The maintainer reviews every PR. A PR is often taken in as a squashed or reworked commit on `main` that credits its author (`Co-authored-by`), and the PR is then closed rather than merged; that is expected. The maintainer may rebase or rework a PR that conflicts with `main` while taking it in.
