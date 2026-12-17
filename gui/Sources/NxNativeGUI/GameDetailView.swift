import AppKit
import NxNativeCore
import SwiftUI
import UniformTypeIdentifiers

struct GameDetailView: View {
    @Bindable var state: AppState
    let game: GameBundle
    let onBack: () -> Void

    enum DetailTab: String, CaseIterable, Identifiable {
        case settings = "Settings"
        case cheats = "Cheats"
        case saves = "Saves & Data"
        case logs = "Logs"
        var id: String { rawValue }
    }

    private struct ActionFeedback: Equatable {
        let message: String
        let isError: Bool
    }

    @State private var selectedTab: DetailTab = .settings
    @State private var settingsFile: LauncherSettingsFile?
    @State private var settingValues: [String: String] = [:]
    @State private var envOverrides: [String: String] = [:]
    @State private var showAdvancedSettings = false

    @State private var cloudSavesFolder = ""
    @State private var selectedUserSlot = 1
    @State private var lanPeers = ""
    @State private var keyMap = ""
    @State private var padMap = ""
    @State private var playerEnvText = ""
    @State private var envSaveFeedback: ActionFeedback?

    @State private var cheatsOverview: CheatsOverview?
    @State private var cheatImportError: String?
    @State private var saveSummary: SaveSummary?
    @State private var backupMessage: ActionFeedback?

    @State private var logSnapshot: LogSnapshot?
    @State private var showingPreviousLog = false
    @State private var logRedOnly = false
    @State private var logSearch = ""
    @State private var copiedLogToken: UUID?
    @State private var missingSourcePath: String?
    @State private var showingTrashConfirmation = false
    @State private var prewarmUpload = true
    @State private var prewarmStatus: String?
    @State private var updatingPrewarm = false
    @State private var activeGameID = ""
    @State private var copiedBuildID: String?
    @State private var isHoveringArtwork = false

    private var currentGame: GameBundle {
        state.games.first(where: { $0.id == game.id }) ?? game
    }

    @State private var isViewVisible = false

    @State private var detailLoadTask: Task<Void, Never>?
    @State private var detailLoadGeneration: UInt64 = 0
    @State private var settingsTask: Task<Void, Never>?
    @State private var settingsGeneration: UInt64 = 0
    @State private var cheatsTask: Task<Void, Never>?
    @State private var cheatsGeneration: UInt64 = 0
    @State private var logTask: Task<Void, Never>?
    @State private var logGeneration: UInt64 = 0
    @State private var envSaveTask: Task<Void, Never>?
    @State private var envSaveGeneration: UInt64 = 0
    @State private var backupTask: Task<Void, Never>?
    @State private var backupGeneration: UInt64 = 0

    @State private var isSavingEnv = false
    @State private var isBackingUpSaves = false
    @State private var isLoadingLog = false

    private var isRunning: Bool {
        state.runningGameIDs.contains(game.id)
    }

    private var isStopping: Bool {
        state.stoppingGameIDs.contains(game.id)
    }

    private var isChangingIcon: Bool {
        state.changingIconGameIDs.contains(game.id)
    }

    var body: some View {
        VStack(spacing: 0) {
            headerSection
            Divider()
            Picker("Game detail sections", selection: $selectedTab) {
                ForEach(DetailTab.allCases) { tab in
                    Text(tab.rawValue).tag(tab)
                }
            }
            .labelsHidden()
            .pickerStyle(.segmented)
            .padding(.horizontal, 20)
            .padding(.vertical, 10)
            Divider()

            Group {
                switch selectedTab {
                case .settings:
                    settingsTab
                case .cheats:
                    cheatsTab
                case .saves:
                    savesTab
                case .logs:
                    logsTab
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .onAppear {
            isViewVisible = true
            reloadAll()
        }
        .onChange(of: game.id) { _, _ in reloadAll() }
        .onDisappear {
            isViewVisible = false
            cancelInFlightReads()
        }
        .alert("Saved source not found", isPresented: Binding(
            get: { missingSourcePath != nil },
            set: { if !$0 { missingSourcePath = nil } }
        )) {
            Button("Choose Source…") {
                missingSourcePath = nil
                if OpenPanelHelper.pickSourceAndRebuild(for: game, state: state) {
                    onBack()
                }
            }
            Button("Cancel", role: .cancel) { missingSourcePath = nil }
        } message: {
            Text("\(game.name)'s saved source path does not exist:\n\(missingSourcePath ?? "")\n\nConnect the drive or choose its new location.")
        }
        .alert("Could Not Import Cheat File", isPresented: Binding(
            get: { cheatImportError != nil },
            set: { if !$0 { cheatImportError = nil } }
        )) {
            Button("OK", role: .cancel) { cheatImportError = nil }
        } message: {
            Text(cheatImportError ?? "")
        }
        .alert("Unable to Change Icon", isPresented: Binding(
            get: { state.iconChangeError != nil },
            set: { if !$0 { state.iconChangeError = nil } }
        )) {
            Button("OK", role: .cancel) { state.iconChangeError = nil }
        } message: {
            Text(state.iconChangeError?.message ?? "")
        }
        .confirmationDialog("Move \(game.name) to Trash?", isPresented: $showingTrashConfirmation, titleVisibility: .visible) {
            Button("Move to Trash", role: .destructive) {
                onBack()
                state.trashGame(game)
            }
        } message: {
            Text("\(game.appURL.path)\n\nMoves the .app bundle to the Trash. Your saves, cheats, and settings in Application Support are kept.")
        }
        .onChange(of: selectedTab) { _, newTab in
            if newTab == .logs {
                reloadLog()
            } else {
                logTask?.cancel()
                logTask = nil
                logGeneration &+= 1
                isLoadingLog = false
            }
        }
        .onChange(of: showingPreviousLog) { _, _ in
            copiedLogToken = nil
            if selectedTab == .logs {
                reloadLog()
            } else {
                logTask?.cancel()
                logTask = nil
                logGeneration &+= 1
                isLoadingLog = false
                logSnapshot = nil
            }
        }
    }

    // MARK: - Header

    private var headerSection: some View {
        HStack(spacing: 16) {
            Button {
                if let imageURL = pickGameIconImage(for: currentGame.name) {
                    state.changeIcon(of: currentGame, to: imageURL)
                }
            } label: {
                GameArtworkView(
                    iconURL: currentGame.iconURL,
                    iconModificationDate: currentGame.iconModificationDate,
                    revision: state.iconRevisions[currentGame.id] ?? 0,
                    size: 76
                )
                .overlay {
                    if isChangingIcon {
                        RoundedRectangle(cornerRadius: 76 * 0.18, style: .continuous)
                            .fill(.black.opacity(0.45))
                            .overlay { ProgressView().controlSize(.small).colorScheme(.dark) }
                    } else if isHoveringArtwork && state.canChangeIcon(currentGame) {
                        RoundedRectangle(cornerRadius: 76 * 0.18, style: .continuous)
                            .fill(.black.opacity(0.42))
                            .overlay {
                                Image(systemName: "photo.badge.plus")
                                    .font(.title3.weight(.semibold))
                                    .foregroundStyle(.white)
                            }
                    }
                }
            }
            .buttonStyle(.plain)
            .disabled(!state.canChangeIcon(currentGame))
            .onHover { isHoveringArtwork = $0 }
            .help("Change app icon…")

            VStack(alignment: .leading, spacing: 5) {
                HStack(spacing: 8) {
                    Text(game.name)
                        .font(.title3.weight(.bold))
                        .lineLimit(2)
                    StatusBadge(game.isSwitch2 ? "Switch 2" : "Switch", tone: game.isSwitch2 ? .danger : .neutral)
                }

                HStack(spacing: 10) {
                    Text("v\(game.version)")
                    Text("·")
                    Text(game.titleID).textSelection(.enabled)
                    if let buildID = game.buildID {
                        Text("·")
                        HStack(spacing: 4) {
                            Text("build \(buildID)").textSelection(.enabled)
                            AccessibleIconButton(
                                systemImage: copiedBuildID == buildID ? "checkmark" : "doc.on.doc",
                                accessibilityLabel: copiedBuildID == buildID ? "Copied build ID \(buildID)" : "Copy build ID \(buildID)",
                                help: copiedBuildID == buildID ? "Copied" : "Copy build ID (\(buildID))"
                            ) {
                                copyBuildID(buildID)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    if let chain = game.chain {
                        Text("·")
                        Text("chain \(chain)")
                    }
                    if let commit = game.commit {
                        Text("·")
                        Text(commit)
                    }
                }
                .font(.caption.monospaced())
                .foregroundStyle(.secondary)

                if let freshness = state.freshness[game.id] {
                    FreshnessLine(freshness: freshness)
                }

                if let result = state.lastSessionResults[game.id] {
                    HStack(spacing: 6) {
                        Image(systemName: result.outcome == "quit" ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                            .foregroundStyle(result.outcome == "quit" ? .green : .orange)
                            .accessibilityHidden(true)
                        Text("Last session: \(result.humanSummary) (\(formatDuration(result.durationSeconds)))")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
            }

            Spacer()

            HStack(spacing: 8) {
                if isRunning {
                    Button(role: .destructive) {
                        state.stopGame(game)
                    } label: {
                        Label(isStopping ? "Force Stop" : "Stop", systemImage: "stop.fill")
                    }
                    .buttonStyle(.borderedProminent)
                } else {
                    let rebuilding = state.isRebuilding(game)
                    let queued = state.isRebuildQueued(game)
                    Button {
                        state.launchGame(game, showNativeLauncher: false)
                    } label: {
                        Label("Play", systemImage: "play.fill")
                            .padding(.horizontal, 8)
                    }
                    .buttonStyle(.borderedProminent)
                    .keyboardShortcut(.return, modifiers: .command)
                    .disabled(rebuilding || isChangingIcon)

                    Button {
                        switch state.rebuild(game) {
                        case .queued:
                            onBack()   // the builder card shows the progress
                        case .running:
                            break
                        case .noSavedBuild:
                            if OpenPanelHelper.pickSourceAndRebuild(for: game, state: state) {
                                onBack()
                            }
                        case .missingInput(let path):
                            missingSourcePath = path
                        }
                    } label: {
                        Label(rebuilding ? "Rebuilding…" : queued ? "Rebuild (queued)" : state.isBuildBusy ? "Queue Rebuild" : "Rebuild",
                              systemImage: "hammer")
                    }
                    .tint(state.freshness[game.id]?.needsRebuild == true ? .orange : nil)
                    .disabled(rebuilding || queued || isChangingIcon)
                    .help(state.savedBuild(for: game).map { "Rebuild over this app with its saved build settings (input \($0.inputPath))" }
                          ?? "Choose this game's source folder or .nup file and rebuild over this app in place")

                    Menu {
                        Button("Launch with Native Settings Window") {
                            state.launchGame(game, showNativeLauncher: true)
                        }
                        .disabled(rebuilding || isChangingIcon)
                        Button(isChangingIcon ? "Changing Icon…" : "Change Icon…") {
                            if let imageURL = pickGameIconImage(for: currentGame.name) {
                                state.changeIcon(of: currentGame, to: imageURL)
                            }
                        }
                        .disabled(!state.canChangeIcon(currentGame))
                        Button("Reveal .app in Finder") {
                            NSWorkspace.shared.activateFileViewerSelecting([game.appURL])
                        }
                        Divider()
                        Button("Open Application Support Folder") {
                            openOrCreateDirectory(game.applicationSupportURL)
                        }
                        Button("Open Screenshots Folder") {
                            openOrCreateDirectory(game.albumURL)
                        }
                        Divider()
                        if state.canRemoveFromLibrary(game) {
                            Button("Remove from Library", role: .destructive) {
                                state.removePinnedApp(game)
                                onBack()
                            }
                        }
                        Button("Move .app to Trash…", role: .destructive) {
                            showingTrashConfirmation = true
                        }
                        .disabled(!state.canTrash(game))
                    } label: {
                        Image(systemName: "ellipsis.circle")
                            .accessibilityHidden(true)
                    }
                    .accessibilityLabel("More actions for \(game.name)")
                }

                Button("Done", action: onBack)
                    .keyboardShortcut(.cancelAction)
            }
        }
        .padding(18)
    }

    // MARK: - Settings Tab

    private var settingsTab: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                if let file = settingsFile, !file.settings.isEmpty {
                    let basicSections = file.settings.orderedSections(basicOnly: true)
                    let advancedSections = file.settings.orderedSections(basicOnly: false)

                    HStack {
                        Text("Game Settings")
                            .font(.headline)
                        Spacer()
                        Button("Reset to Tested Defaults") {
                            game.preferences.resetToDefaults(
                                settings: file.settings,
                                fixedKeys: Set(envOverrides.keys)
                            )
                            reloadSettings()
                        }
                        .controlSize(.small)
                    }

                    ForEach(basicSections, id: \.self) { section in
                        settingsSectionBox(
                            title: section,
                            rows: file.settings.filter { $0.isBasic && $0.sectionTitle == section && $0.isVisible(given: settingValues) }
                        )
                    }

                    if !advancedSections.isEmpty {
                        DisclosureGroup("Advanced Settings", isExpanded: $showAdvancedSettings) {
                            VStack(alignment: .leading, spacing: 14) {
                                ForEach(advancedSections, id: \.self) { section in
                                    let rows = file.settings.filter { !$0.isBasic && $0.sectionTitle == section && $0.isVisible(given: settingValues) }
                                    if !rows.isEmpty {
                                        settingsSectionBox(title: section, rows: rows)
                                    }
                                }
                            }
                            .padding(.top, 8)
                        }
                        .font(.headline)
                    }
                } else {
                    GroupBox("Game Settings") {
                        Text("This app bundle does not include Contents/Resources/dm/launcher.json. It launches with its built-in defaults.")
                            .foregroundStyle(.secondary)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(6)
                    }
                }

                if game.supportsPrewarmManifest || game.supportsPrewarmUpload {
                    prewarmBox
                }

                // Account, Cloud Saves, Controls, LAN
                GroupBox("Account, Cloud Saves & Controls") {
                    VStack(alignment: .leading, spacing: 12) {
                        HStack {
                            Text("Preselected User")
                                .frame(width: 150, alignment: .leading)
                            Picker("Preselected User", selection: $selectedUserSlot) {
                                ForEach(saveSummary?.users ?? [LocalUserProfile(slot: 1, nickname: "Player", saveDirURL: game.saveURL)]) { user in
                                    Text("User \(user.slot): \(user.nickname)").tag(user.slot)
                                }
                            }
                            .labelsHidden()
                            .frame(maxWidth: 260)
                            .onChange(of: selectedUserSlot) { _, newValue in
                                game.preferences.selectedUserSlot = newValue
                            }
                        }

                        Divider()

                        AccessiblePathRow(
                            title: "Cloud Saves Folder",
                            placeholder: "Off (or 'icloud' for iCloud Drive)",
                            text: $cloudSavesFolder,
                            labelWidth: 150,
                            labelFont: nil,
                            spacing: nil,
                            onSubmit: { game.preferences.cloudSavesFolder = cloudSavesFolder },
                            onChoose: { pickCloudFolder() }
                        ) {
                            Button("iCloud") {
                                cloudSavesFolder = "icloud"
                                game.preferences.cloudSavesFolder = "icloud"
                            }
                            if !cloudSavesFolder.isEmpty {
                                Button("Clear") {
                                    cloudSavesFolder = ""
                                    game.preferences.cloudSavesFolder = ""
                                }
                            }
                        }

                        Divider()

                        AccessibleFieldRow(
                            title: "LAN Peers",
                            placeholder: "IPv4 addresses (comma or space separated)",
                            text: $lanPeers,
                            labelWidth: 150,
                            onSubmit: { game.preferences.lanPeers = lanPeers }
                        )

                        AccessibleFieldRow(
                            title: "Controller Map",
                            placeholder: "e.g. A=B,B=A,X=Y,Y=X",
                            text: $padMap,
                            labelWidth: 150,
                            fieldFont: .body.monospaced(),
                            onSubmit: { game.preferences.padMap = padMap }
                        )

                        AccessibleFieldRow(
                            title: "Keyboard Map",
                            placeholder: "DM_KEYMAP override",
                            text: $keyMap,
                            labelWidth: 150,
                            fieldFont: .body.monospaced(),
                            onSubmit: { game.preferences.keyMap = keyMap }
                        )

                        HStack {
                            Spacer()
                            Button("Save Preferences") {
                                game.preferences.cloudSavesFolder = cloudSavesFolder
                                game.preferences.lanPeers = lanPeers
                                game.preferences.padMap = padMap
                                game.preferences.keyMap = keyMap
                            }
                            .controlSize(.small)
                        }
                    }
                    .padding(8)
                }

                // Player env.txt editor
                GroupBox("Player Environment Overrides (env.txt)") {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("One KEY=VALUE per line in ~/Library/Application Support/nxnative/\(game.titleID)/env.txt. Overrides saved choices above.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        TextEditor(text: $playerEnvText)
                            .font(.system(.body, design: .monospaced))
                            .frame(minHeight: 90, maxHeight: 150)
                            .overlay(RoundedRectangle(cornerRadius: 6).strokeBorder(Color.primary.opacity(0.15)))
                            .accessibilityLabel("Player environment overrides")
                        HStack {
                            if let envSaveFeedback {
                                Text(envSaveFeedback.message)
                                    .font(.caption)
                                    .foregroundStyle(envSaveFeedback.isError ? .red : .green)
                            }
                            Spacer()
                            if isSavingEnv {
                                ProgressView()
                                    .controlSize(.small)
                            }
                            Button("Save env.txt") {
                                savePlayerEnvFile()
                            }
                            .controlSize(.small)
                            .disabled(isSavingEnv)
                        }
                    }
                    .padding(8)
                }
            }
            .padding(20)
        }
    }

    @ViewBuilder
    private func settingsSectionBox(title: String, rows: [LauncherSetting]) -> some View {
        if !rows.isEmpty {
            GroupBox(title) {
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(Array(rows.enumerated()), id: \.element.id) { idx, setting in
                        if idx > 0 { Divider() }
                        settingRow(setting)
                    }
                }
                .padding(8)
            }
        }
    }

    @ViewBuilder
    private func settingRow(_ setting: LauncherSetting) -> some View {
        let isFixed = envOverrides[setting.env] != nil
        let currentValue = settingValues[setting.env] ?? setting.defaultValue
        let isHandheld = (settingValues["DM_OPMODE"] ?? "1") == "0"

        HStack(alignment: .center, spacing: 16) {
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(setting.label)
                        .font(.body.weight(.medium))
                    if isFixed {
                        StatusBadge("Set in env.txt", tone: .warning)
                    } else if !setting.isDefault(currentValue) {
                        StatusBadge("Modified", tone: .info)
                            .help("Modified from tested default")
                            .accessibilityLabel("Modified from tested default")
                    }
                }
                if !setting.note.isEmpty {
                    Text(setting.note)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }

            Spacer(minLength: 16)

            switch setting.kind {
            case "choice":
                Picker(setting.label, selection: Binding(
                    get: { currentValue },
                    set: { newVal in
                        settingValues[setting.env] = newVal
                        game.preferences.saveSetting(setting, value: newVal)
                    }
                )) {
                    ForEach(setting.choiceOptions, id: \.value) { opt in
                        Text(opt.label).tag(opt.value)
                    }
                }
                .labelsHidden()
                .frame(maxWidth: 230)
                .disabled(isFixed)

            case "toggle":
                Toggle(setting.label, isOn: Binding(
                    get: { currentValue == setting.onValue },
                    set: { isOn in
                        let newVal = isOn ? setting.onValue : setting.offValue
                        settingValues[setting.env] = newVal
                        game.preferences.saveSetting(setting, value: newVal)
                    }
                ))
                .labelsHidden()
                .toggleStyle(.switch)
                .disabled(isFixed)

            case "range":
                if let spec = setting.rangeSpec, let numeric = setting.validRangeValue(currentValue) {
                    HStack(spacing: 10) {
                        Text(setting.formattedRangeLabel(for: numeric, handheld: isHandheld))
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(.secondary)
                            .frame(minWidth: 110, alignment: .trailing)
                        Slider(
                            value: Binding(
                                get: { numeric },
                                set: { newVal in
                                    let snapped = (newVal / spec.step).rounded() * spec.step
                                    let clamped = min(max(snapped, spec.bounds.lowerBound), spec.bounds.upperBound)
                                    let formatted = String(format: "%.2f", clamped)
                                    settingValues[setting.env] = formatted
                                    game.preferences.saveSetting(setting, value: formatted)
                                }
                            ),
                            in: spec.bounds,
                            step: spec.step
                        )
                        .frame(width: 160)
                        .disabled(isFixed)
                        .accessibilityLabel(setting.label)
                        .accessibilityValue(setting.formattedRangeLabel(for: numeric, handheld: isHandheld))
                    }
                } else {
                    Text(currentValue)
                        .font(.body.monospaced())
                        .foregroundStyle(.secondary)
                }

            default:
                Text(currentValue)
                    .font(.body.monospaced())
                    .foregroundStyle(.secondary)
            }
        }
    }

    // MARK: - Cheats Tab

    private var cheatsTab: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 12) {
                if let overview = cheatsOverview {
                    Toggle("Cheats Enabled (Master Switch)", isOn: Binding(
                        get: { !overview.masterSwitchOff },
                        set: { enabled in
                            setCheatsMasterSwitch(enabled: enabled, folderURL: overview.folderURL)
                        }
                    ))
                    .toggleStyle(.switch)
                }

                Spacer()

                Button {
                    importCheatFile()
                } label: {
                    Label("Import .txt…", systemImage: "square.and.arrow.down")
                }

                Button {
                    openOrCreateDirectory(effectiveCheatsFolder)
                } label: {
                    Label("Open Cheats Folder", systemImage: "folder")
                }
            }
            .padding(.horizontal, 20)
            .padding(.top, 14)

            if !game.programBuildIDs.isEmpty {
                HStack(spacing: 10) {
                    if game.programBuildIDs.count == 1, let buildID = game.buildID {
                        Text("This game: v\(game.version) · build \(buildID)")
                            .font(.callout.monospaced())
                            .textSelection(.enabled)
                        Spacer()
                        Button {
                            copyBuildID(buildID)
                        } label: {
                            Label(copiedBuildID == buildID ? "Copied" : "Copy Build ID",
                                  systemImage: copiedBuildID == buildID ? "checkmark" : "doc.on.doc")
                        }
                        .controlSize(.small)
                    } else {
                        VStack(alignment: .leading, spacing: 6) {
                            Text("This game: v\(game.version) · \(game.programBuildIDs.count) programs")
                                .font(.callout.monospaced())
                            HStack(spacing: 8) {
                                ForEach(game.programBuildIDs, id: \.self) { bid in
                                    HStack(spacing: 4) {
                                        Text(bid)
                                            .font(.caption.monospaced())
                                            .textSelection(.enabled)
                                        AccessibleIconButton(
                                            systemImage: copiedBuildID == bid ? "checkmark" : "doc.on.doc",
                                            accessibilityLabel: copiedBuildID == bid ? "Copied build ID \(bid)" : "Copy build ID \(bid)",
                                            help: copiedBuildID == bid ? "Copied" : "Copy build ID (\(bid))",
                                            font: .caption
                                        ) {
                                            copyBuildID(bid)
                                        }
                                        .buttonStyle(.plain)
                                    }
                                    .padding(.horizontal, 8)
                                    .padding(.vertical, 3)
                                    .background(.quaternary, in: Capsule())
                                }
                            }
                        }
                        Spacer()
                    }
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .background(.secondary.opacity(0.08), in: RoundedRectangle(cornerRadius: 8))
                .padding(.horizontal, 20)
            }

            if cheatsOverview?.safeModeFlagPresent == true {
                HStack(spacing: 8) {
                    Image(systemName: "exclamationmark.shield.fill")
                        .foregroundStyle(.orange)
                        .accessibilityHidden(true)
                    Text("Safe-mode flag detected from a previous crash with cheats active. The host will start with cheats off until restored in the in-game Cheats window.")
                        .font(.caption)
                }
                .padding(10)
                .background(.orange.opacity(0.12), in: RoundedRectangle(cornerRadius: 8))
                .padding(.horizontal, 20)
            }

            if let overview = cheatsOverview, !overview.buildFiles.isEmpty {
                let sortedFiles = overview.buildFiles.sorted { lhs, rhs in
                    let lm = game.matchesCheatBuildID(lhs.buildID)
                    let rm = game.matchesCheatBuildID(rhs.buildID)
                    if lm != rm { return lm }
                    return lhs.buildID.localizedCaseInsensitiveCompare(rhs.buildID) == .orderedAscending
                }
                ScrollView {
                    VStack(alignment: .leading, spacing: 16) {
                        ForEach(sortedFiles) { buildFile in
                            let knownBuild = !game.programBuildIDs.isEmpty
                            let isThisGame = knownBuild && game.matchesCheatBuildID(buildFile.buildID)
                            GroupBox {
                                VStack(alignment: .leading, spacing: 8) {
                                    HStack(spacing: 8) {
                                        Text("Build \(buildFile.buildID)")
                                            .font(.headline.monospaced())
                                        if knownBuild {
                                            StatusBadge(
                                                isThisGame ? "This game" : "Another version",
                                                tone: isThisGame ? .success : .warning
                                            )
                                        }
                                        Spacer()
                                        let enabledCount = buildFile.entries.filter { $0.kind == .cheat && $0.enabled }.count
                                        Text("\(enabledCount) active")
                                            .font(.caption)
                                            .foregroundStyle(.secondary)
                                    }
                                    if knownBuild && !isThisGame {
                                        Text("Addresses in this file are for another version and will not load for this game.")
                                            .font(.caption)
                                            .foregroundStyle(.secondary)
                                    }
                                    Divider()
                                    ForEach(buildFile.entries) { entry in
                                        HStack {
                                            if entry.kind == .cheat {
                                                Toggle(entry.displayName, isOn: Binding(
                                                    get: { entry.enabled },
                                                    set: { newVal in
                                                        toggleCheat(buildFile: buildFile, entry: entry, enabled: newVal)
                                                    }
                                                ))
                                            } else if entry.kind == .master {
                                                Label("\(entry.displayName) (Master — always on)", systemImage: "lock.fill")
                                                    .foregroundStyle(.secondary)
                                            } else {
                                                Text(entry.displayName)
                                                    .font(.subheadline.weight(.semibold))
                                                    .foregroundStyle(.secondary)
                                                    .padding(.top, 4)
                                            }
                                            Spacer()
                                            if let sec = entry.section {
                                                Text(sec)
                                                    .font(.caption2)
                                                    .foregroundStyle(.secondary)
                                                    .padding(.horizontal, 6)
                                                    .padding(.vertical, 2)
                                                    .background(.quaternary, in: Capsule())
                                            }
                                        }
                                    }
                                }
                                .padding(6)
                            }
                        }
                    }
                    .padding(.horizontal, 20)
                    .padding(.bottom, 20)
                }
            } else {
                let fileHint = game.buildID.map { "\($0).txt" } ?? "<build ID>.txt"
                ContentUnavailableView(
                    "No Cheat Files",
                    systemImage: "wand.and.stars",
                    description: Text("Import an Atmosphère \(fileHint) cheat file or drop files into \(effectiveCheatsFolder.path).")
                )
            }
        }
    }

    // MARK: - Saves & Data Tab

    private var savesTab: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                GroupBox("Save Data Summary") {
                    VStack(alignment: .leading, spacing: 10) {
                        if let summary = saveSummary, summary.exists {
                            LabeledContent("Total Size", value: ByteCountFormatter.string(fromByteCount: summary.totalBytes, countStyle: .file))
                            LabeledContent("Files", value: "\(summary.fileCount)")
                            if let mod = summary.lastModified {
                                LabeledContent("Last Modified", value: mod.formatted(date: .abbreviated, time: .shortened))
                            }
                            LabeledContent("Local Users", value: summary.users.map { "\($0.nickname) (User \($0.slot))" }.joined(separator: ", "))
                            LabeledContent("Device Save", value: summary.hasDeviceSave ? "Present" : "None")
                            LabeledContent("Cloud Sync Baseline", value: summary.hasSyncState ? "Synced" : "None")
                        } else {
                            Text("No local save data found yet. Launch the game once to initialize its save directory.")
                                .foregroundStyle(.secondary)
                        }

                        Divider()

                        HStack(spacing: 10) {
                            Button {
                                backupSaves()
                            } label: {
                                Label("Backup Saves…", systemImage: "archivebox")
                            }
                            .disabled(saveSummary?.exists != true || isBackingUpSaves)

                            if isBackingUpSaves {
                                ProgressView()
                                    .controlSize(.small)
                            }

                            Button {
                                openOrCreateDirectory(saveSummary?.saveURL ?? game.saveURL)
                            } label: {
                                Label("Reveal Save Folder", systemImage: "folder")
                            }

                            Button {
                                openOrCreateDirectory(game.albumURL)
                            } label: {
                                Label("Reveal Screenshots", systemImage: "photo.on.rectangle")
                            }

                            Button {
                                openOrCreateDirectory(game.applicationSupportURL)
                            } label: {
                                Label("Application Support", systemImage: "folder.badge.gearshape")
                            }
                        }

                        if let backupMessage {
                            Text(backupMessage.message)
                                .font(.caption)
                                .foregroundStyle(backupMessage.isError ? .red : .green)
                        }
                    }
                    .padding(8)
                }

                GroupBox("App Bundle Info") {
                    VStack(alignment: .leading, spacing: 8) {
                        LabeledContent("Bundle Path", value: game.appURL.path)
                        LabeledContent("Bundle Identifier", value: game.bundleID)
                        LabeledContent("Title ID", value: game.titleID)
                        LabeledContent("Language", value: game.language)
                        if let commit = game.commit {
                            LabeledContent("nxnative Commit", value: commit)
                        }
                        if let chain = game.chain {
                            LabeledContent("Shader Chain", value: chain)
                        }
                    }
                    .textSelection(.enabled)
                    .padding(8)
                }
            }
            .padding(20)
        }
    }

    // MARK: - Logs Tab

    private var logsTab: some View {
        VStack(spacing: 0) {
            HStack(spacing: 12) {
                Picker("Log File", selection: $showingPreviousLog) {
                    Text("Latest (.log)").tag(false)
                    Text("Previous (.prev.log)").tag(true)
                }
                .pickerStyle(.segmented)
                .frame(width: 240)

                Toggle("[RED] Only (\(logSnapshot?.redLines.count ?? 0))", isOn: $logRedOnly)
                    .toggleStyle(.checkbox)

                TextField("Filter log…", text: $logSearch)
                    .textFieldStyle(.roundedBorder)
                    .frame(maxWidth: 220)

                Spacer()

                if isLoadingLog {
                    ProgressView()
                        .controlSize(.small)
                }

                Button {
                    reloadLog()
                } label: {
                    Label("Refresh", systemImage: "arrow.clockwise")
                }
                .disabled(isLoadingLog)

                Button {
                    copyLog()
                } label: {
                    Label(copiedLogToken != nil ? "Copied" : "Copy",
                          systemImage: copiedLogToken != nil ? "checkmark" : "doc.on.doc")
                }
                .disabled(logSnapshot?.exists != true)

                Button {
                    let target = showingPreviousLog ? game.prevLogURL : game.logURL
                    if FileManager.default.fileExists(atPath: target.path) {
                        NSWorkspace.shared.activateFileViewerSelecting([target])
                    } else {
                        openOrCreateDirectory(target.deletingLastPathComponent())
                    }
                } label: {
                    Label("Reveal", systemImage: "folder")
                }
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 10)

            Divider()

            if let snap = logSnapshot, snap.exists {
                let displayedText = filteredLogText(snap)
                ScrollView {
                    Text(displayedText.isEmpty ? "(No matching lines)" : displayedText)
                        .font(.system(.caption, design: .monospaced))
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .textSelection(.enabled)
                        .padding(14)
                }
                .background(Color(nsColor: .textBackgroundColor))
            } else {
                ContentUnavailableView(
                    "No Log File Yet",
                    systemImage: "doc.text",
                    description: Text("Logs appear at ~/Library/Logs/nxnative/\(game.titleID).log after launching the game.")
                )
            }
        }
    }

    // MARK: - Actions & Loaders

    /// The launcher window's Prewarm rows (Launcher.swift): the community list update, run by the app itself
    /// (`--update-prewarm`), and the community upload choice (`prewarm.upload`).
    private var prewarmBox: some View {
        GroupBox("Prewarm") {
            VStack(alignment: .leading, spacing: 10) {
                if game.supportsPrewarmManifest {
                    if game.canUpdatePrewarm {
                        HStack(spacing: 10) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text("Update prewarm list")
                                Text(prewarmStatus ?? "Download the latest community prewarm list from GitHub.")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                            Spacer()
                            if updatingPrewarm { ProgressView().controlSize(.small) }
                            Button("Update") {
                                updatingPrewarm = true
                                prewarmStatus = "Checking GitHub…"
                                let target = game
                                activeGameID = target.id
                                Task.detached(priority: .userInitiated) {
                                    let result = PrewarmListUpdate.run(target)
                                    await MainActor.run {
                                        updatingPrewarm = false
                                        guard activeGameID == target.id else { return }
                                        prewarmStatus = result.summary
                                        let priority: NSAccessibilityPriorityLevel
                                        if case .failed = result {
                                            priority = .high
                                        } else {
                                            priority = .medium
                                        }
                                        AccessibilityAnnouncer.announce(result.summary, priority: priority)
                                    }
                                }
                            }
                            .disabled(updatingPrewarm)
                        }
                    } else {
                        Text("Rebuild this app to update its prewarm list from here (it was packed before it could do it without its window).")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                if game.supportsPrewarmUpload {
                    Toggle(isOn: Binding(get: { prewarmUpload }, set: { prewarmUpload = $0; game.preferences.prewarmUpload = $0 })) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("Contribute prewarm lists automatically")
                            Text("Downloads the latest GitHub prewarm list and sends only added pso_user.tsv rows, the game title ID, and version to the nxnative inbox.")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    }
                    .toggleStyle(.switch)
                }
            }
            .padding(6)
        }
    }

    private struct SettingsSnapshot: Sendable {
        let envOverrides: [String: String]
        let settingsFile: LauncherSettingsFile?
        let settingValues: [String: String]
        let cloudSavesFolder: String
        let prewarmUpload: Bool
        let prewarmStatus: String?
        let selectedUserSlot: Int
        let lanPeers: String
        let keyMap: String
        let padMap: String
        let playerEnvText: String
    }

    nonisolated private static func loadMergedEnvOverrides(
        playerEnvText: String,
        bundleEnvURL: URL
    ) -> [String: String] {
        var merged = PreferencesStore.parseEnvFile(at: bundleEnvURL)
        for (key, value) in PreferencesStore.parseEnvText(playerEnvText) {
            merged[key] = value
        }
        return merged
    }

    nonisolated private static func loadSettingsSnapshot(
        for game: GameBundle,
        playerEnvText: String,
        envOverrides: [String: String],
        includePrewarmStatus: Bool
    ) -> SettingsSnapshot {
        let file = game.loadSettingsFile()
        let prefs = game.preferences
        let values = file.map { prefs.loadValues(for: $0.settings, envOverrides: envOverrides) } ?? [:]
        let prewarm = includePrewarmStatus
            ? PrewarmListUpdate.installedSummary(for: game, envOverrides: envOverrides)
            : nil
        return SettingsSnapshot(
            envOverrides: envOverrides,
            settingsFile: file,
            settingValues: values,
            cloudSavesFolder: prefs.cloudSavesFolder,
            prewarmUpload: prefs.prewarmUpload,
            prewarmStatus: prewarm,
            selectedUserSlot: prefs.selectedUserSlot,
            lanPeers: prefs.lanPeers,
            keyMap: prefs.keyMap,
            padMap: prefs.padMap,
            playerEnvText: playerEnvText
        )
    }

    private func applySettingsSnapshot(_ snapshot: SettingsSnapshot, clearEnvFeedback: Bool) {
        envOverrides = snapshot.envOverrides
        settingsFile = snapshot.settingsFile
        settingValues = snapshot.settingValues
        cloudSavesFolder = snapshot.cloudSavesFolder
        prewarmUpload = snapshot.prewarmUpload
        if !updatingPrewarm {
            prewarmStatus = snapshot.prewarmStatus
        }
        selectedUserSlot = snapshot.selectedUserSlot
        lanPeers = snapshot.lanPeers
        keyMap = snapshot.keyMap
        padMap = snapshot.padMap
        playerEnvText = snapshot.playerEnvText
        if clearEnvFeedback {
            envSaveFeedback = nil
        }
    }

    private func cancelInFlightReads() {
        detailLoadTask?.cancel()
        detailLoadTask = nil
        detailLoadGeneration &+= 1

        settingsTask?.cancel()
        settingsTask = nil
        settingsGeneration &+= 1

        cheatsTask?.cancel()
        cheatsTask = nil
        cheatsGeneration &+= 1

        logTask?.cancel()
        logTask = nil
        logGeneration &+= 1
        isLoadingLog = false

        envSaveTask?.cancel()
        envSaveTask = nil
        envSaveGeneration &+= 1
        isSavingEnv = false
    }

    private func reloadAll() {
        let switchingGames = activeGameID != game.id
        activeGameID = game.id
        cancelInFlightReads()
        cheatImportError = nil
        envSaveFeedback = nil
        copiedLogToken = nil
        if switchingGames {
            updatingPrewarm = false
            copiedBuildID = nil
            settingsFile = nil
            settingValues = [:]
            envOverrides = [:]
            playerEnvText = ""
            cheatsOverview = nil
            saveSummary = nil
            backupMessage = nil
            logSnapshot = nil
            prewarmStatus = nil
        }

        if selectedTab == .logs {
            reloadLog()
        } else {
            logSnapshot = nil
        }

        let target = game
        let targetGameID = game.id
        let detailGen = detailLoadGeneration
        let settingsGen = settingsGeneration
        let cheatsGen = cheatsGeneration
        let includePrewarm = !updatingPrewarm

        detailLoadTask = Task.detached(priority: .userInitiated) {
            let rawPlayerEnv = (try? String(contentsOf: target.playerEnvURL, encoding: .utf8)) ?? ""
            let overrides = Self.loadMergedEnvOverrides(
                playerEnvText: rawPlayerEnv,
                bundleEnvURL: target.bundleEnvURL
            )
            guard !Task.isCancelled else { return }

            let settings = Self.loadSettingsSnapshot(
                for: target,
                playerEnvText: rawPlayerEnv,
                envOverrides: overrides,
                includePrewarmStatus: includePrewarm
            )
            guard !Task.isCancelled else { return }
            await MainActor.run {
                guard !Task.isCancelled,
                      detailLoadGeneration == detailGen,
                      settingsGeneration == settingsGen,
                      activeGameID == targetGameID else { return }
                applySettingsSnapshot(settings, clearEnvFeedback: true)
            }

            guard !Task.isCancelled else { return }
            let cheatsFolder = CheatsStore.resolveCheatsFolder(for: target, envOverrides: overrides)
            let overview = CheatsStore.loadOverview(cheatsFolder: cheatsFolder, titleID: target.titleID)
            guard !Task.isCancelled else { return }
            await MainActor.run {
                guard !Task.isCancelled,
                      detailLoadGeneration == detailGen,
                      cheatsGeneration == cheatsGen,
                      activeGameID == targetGameID else { return }
                cheatsOverview = overview
            }

            guard !Task.isCancelled else { return }
            let saveURL = SaveAndLogInspector.resolveSaveURL(for: target, envOverrides: overrides)
            let summary = SaveAndLogInspector.inspectSaves(saveURL: saveURL)
            guard !Task.isCancelled else { return }
            await MainActor.run {
                guard !Task.isCancelled,
                      detailLoadGeneration == detailGen,
                      activeGameID == targetGameID else { return }
                saveSummary = summary
            }
        }
    }

    private func reloadSettings() {
        settingsTask?.cancel()
        settingsGeneration &+= 1
        let generation = settingsGeneration
        let target = game
        let targetGameID = game.id
        let includePrewarm = !updatingPrewarm

        settingsTask = Task.detached(priority: .userInitiated) {
            let rawPlayerEnv = (try? String(contentsOf: target.playerEnvURL, encoding: .utf8)) ?? ""
            let overrides = Self.loadMergedEnvOverrides(
                playerEnvText: rawPlayerEnv,
                bundleEnvURL: target.bundleEnvURL
            )
            guard !Task.isCancelled else { return }
            let settings = Self.loadSettingsSnapshot(
                for: target,
                playerEnvText: rawPlayerEnv,
                envOverrides: overrides,
                includePrewarmStatus: includePrewarm
            )
            guard !Task.isCancelled else { return }
            await MainActor.run {
                guard !Task.isCancelled,
                      settingsGeneration == generation,
                      activeGameID == targetGameID else { return }
                applySettingsSnapshot(settings, clearEnvFeedback: true)
            }
        }
    }

    private var effectiveCheatsFolder: URL {
        cheatsOverview?.folderURL ?? game.cheatsURL
    }

    private func reloadLog() {
        logTask?.cancel()
        logGeneration &+= 1
        let generation = logGeneration
        let targetGameID = game.id
        let targetURL = showingPreviousLog ? game.prevLogURL : game.logURL
        isLoadingLog = true

        logTask = Task.detached(priority: .userInitiated) {
            let snapshot = SaveAndLogInspector.readLog(at: targetURL)
            guard !Task.isCancelled else { return }
            await MainActor.run {
                guard !Task.isCancelled,
                      logGeneration == generation,
                      activeGameID == targetGameID else { return }
                logSnapshot = snapshot
                isLoadingLog = false
            }
        }
    }

    private func filteredLogText(_ snap: LogSnapshot) -> String {
        snap.filteredText(redOnly: logRedOnly, search: logSearch)
    }

    private func setCheatsMasterSwitch(enabled: Bool, folderURL: URL) {
        let previousTask = cheatsTask
        previousTask?.cancel()
        cheatsGeneration &+= 1
        let generation = cheatsGeneration
        let targetGameID = game.id
        let titleID = game.titleID

        cheatsTask = Task.detached(priority: .userInitiated) {
            await previousTask?.value
            try? CheatsStore.setMasterSwitchOff(!enabled, cheatsFolder: folderURL, titleID: titleID)
            guard !Task.isCancelled else { return }
            let overview = CheatsStore.loadOverview(cheatsFolder: folderURL, titleID: titleID)
            guard !Task.isCancelled else { return }
            await MainActor.run {
                guard !Task.isCancelled,
                      cheatsGeneration == generation,
                      activeGameID == targetGameID else { return }
                cheatsOverview = overview
            }
        }
    }

    private func toggleCheat(buildFile: CheatBuildFile, entry: CheatEntry, enabled: Bool) {
        var enabledKeys = buildFile.entries
            .filter { $0.kind == .cheat && $0.enabled }
            .map(\.id)
        if enabled {
            if !enabledKeys.contains(entry.id) { enabledKeys.append(entry.id) }
        } else {
            enabledKeys.removeAll { $0 == entry.id }
        }

        let previousTask = cheatsTask
        previousTask?.cancel()
        cheatsGeneration &+= 1
        let generation = cheatsGeneration
        let target = game
        let targetGameID = game.id
        let enabledFileURL = buildFile.enabledFileURL
        let folderURL = cheatsOverview?.folderURL
        let keysToWrite = enabledKeys

        cheatsTask = Task.detached(priority: .userInitiated) {
            await previousTask?.value
            try? CheatsStore.writeEnabledKeys(keysToWrite, to: enabledFileURL)
            guard !Task.isCancelled else { return }
            let folder = folderURL ?? CheatsStore.resolveCheatsFolder(for: target)
            let overview = CheatsStore.loadOverview(cheatsFolder: folder, titleID: target.titleID)
            guard !Task.isCancelled else { return }
            await MainActor.run {
                guard !Task.isCancelled,
                      cheatsGeneration == generation,
                      activeGameID == targetGameID else { return }
                cheatsOverview = overview
            }
        }
    }

    private func copyBuildID(_ buildID: String) {
        let pb = NSPasteboard.general
        pb.clearContents()
        pb.setString(buildID, forType: .string)
        copiedBuildID = buildID
        AccessibilityAnnouncer.announce("Copied build ID \(buildID)")
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
            if copiedBuildID == buildID {
                copiedBuildID = nil
            }
        }
    }

    private func copyLog() {
        guard let text = logSnapshot?.content, !text.isEmpty else { return }
        let pb = NSPasteboard.general
        pb.clearContents()
        pb.setString(text, forType: .string)
        let token = UUID()
        copiedLogToken = token
        let announcement = showingPreviousLog ? "Copied previous log to clipboard" : "Copied latest log to clipboard"
        AccessibilityAnnouncer.announce(announcement)
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
            if copiedLogToken == token {
                copiedLogToken = nil
            }
        }
    }

    private func importCheatFile() {
        guard let url = OpenPanelHelper.pickURL(
            title: "Import Atmosphère Cheat File (.txt)",
            canChooseFiles: true,
            canChooseDirectories: false,
            allowedContentTypes: [.plainText]
        ) else { return }

        let previousTask = cheatsTask
        previousTask?.cancel()
        cheatsGeneration &+= 1
        let generation = cheatsGeneration
        let target = game
        let targetGameID = game.id
        let folderURL = cheatsOverview?.folderURL

        cheatsTask = Task.detached(priority: .userInitiated) {
            await previousTask?.value
            let folder = folderURL ?? CheatsStore.resolveCheatsFolder(for: target)
            do {
                _ = try CheatsStore.importCheatFile(from: url, into: folder)
                guard !Task.isCancelled else { return }
                let overview = CheatsStore.loadOverview(cheatsFolder: folder, titleID: target.titleID)
                guard !Task.isCancelled else { return }
                await MainActor.run {
                    guard !Task.isCancelled,
                          cheatsGeneration == generation,
                          activeGameID == targetGameID else { return }
                    cheatImportError = nil
                    cheatsOverview = overview
                }
            } catch {
                let message = error.localizedDescription
                await MainActor.run {
                    guard !Task.isCancelled,
                          cheatsGeneration == generation,
                          activeGameID == targetGameID else { return }
                    cheatImportError = message
                }
            }
        }
    }

    private func pickCloudFolder() {
        if let url = OpenPanelHelper.pickURL(
            title: "Choose Cloud Saves Folder",
            canChooseFiles: false,
            canChooseDirectories: true
        ) {
            cloudSavesFolder = url.path
            game.preferences.cloudSavesFolder = url.path
        }
    }

    private func savePlayerEnvFile() {
        guard !isSavingEnv else { return }

        detailLoadTask?.cancel()
        detailLoadTask = nil
        detailLoadGeneration &+= 1
        settingsTask?.cancel()
        settingsTask = nil
        settingsGeneration &+= 1
        cheatsTask?.cancel()
        cheatsTask = nil
        cheatsGeneration &+= 1
        envSaveTask?.cancel()
        envSaveGeneration &+= 1

        isSavingEnv = true
        envSaveFeedback = nil

        let target = game
        let targetGameID = game.id
        let textToSave = playerEnvText
        let detailGen = detailLoadGeneration
        let settingsGen = settingsGeneration
        let cheatsGen = cheatsGeneration
        let envGen = envSaveGeneration
        let includePrewarm = !updatingPrewarm

        envSaveTask = Task.detached(priority: .userInitiated) {
            do {
                let fm = FileManager.default
                try fm.createDirectory(at: target.applicationSupportURL, withIntermediateDirectories: true)
                let trimmed = textToSave.trimmingCharacters(in: .whitespacesAndNewlines)
                let writtenText: String
                if trimmed.isEmpty {
                    if fm.fileExists(atPath: target.playerEnvURL.path) {
                        try fm.removeItem(at: target.playerEnvURL)
                    }
                    writtenText = ""
                } else {
                    let normalized = textToSave.hasSuffix("\n") ? textToSave : textToSave + "\n"
                    try normalized.write(to: target.playerEnvURL, atomically: true, encoding: .utf8)
                    writtenText = normalized
                }

                guard !Task.isCancelled else {
                    await MainActor.run {
                        if envSaveGeneration == envGen {
                            isSavingEnv = false
                        }
                    }
                    return
                }

                let overrides = Self.loadMergedEnvOverrides(
                    playerEnvText: writtenText,
                    bundleEnvURL: target.bundleEnvURL
                )
                let settings = Self.loadSettingsSnapshot(
                    for: target,
                    playerEnvText: writtenText,
                    envOverrides: overrides,
                    includePrewarmStatus: includePrewarm
                )
                let cheatsFolder = CheatsStore.resolveCheatsFolder(for: target, envOverrides: overrides)
                let overview = CheatsStore.loadOverview(cheatsFolder: cheatsFolder, titleID: target.titleID)
                let saveURL = SaveAndLogInspector.resolveSaveURL(for: target, envOverrides: overrides)
                let summary = SaveAndLogInspector.inspectSaves(saveURL: saveURL)

                await MainActor.run {
                    if envSaveGeneration == envGen {
                        isSavingEnv = false
                    }
                    guard !Task.isCancelled,
                          envSaveGeneration == envGen,
                          activeGameID == targetGameID else { return }
                    if settingsGeneration == settingsGen {
                        applySettingsSnapshot(settings, clearEnvFeedback: false)
                    }
                    if cheatsGeneration == cheatsGen {
                        cheatsOverview = overview
                    }
                    if detailLoadGeneration == detailGen {
                        saveSummary = summary
                    }
                    envSaveFeedback = ActionFeedback(message: "Saved", isError: false)
                    AccessibilityAnnouncer.announce("Saved env.txt")
                }
            } catch {
                let errorMessage = "Error: \(error.localizedDescription)"
                await MainActor.run {
                    if envSaveGeneration == envGen {
                        isSavingEnv = false
                    }
                    guard !Task.isCancelled,
                          envSaveGeneration == envGen,
                          activeGameID == targetGameID else { return }
                    envSaveFeedback = ActionFeedback(message: errorMessage, isError: true)
                    AccessibilityAnnouncer.announce(errorMessage, priority: .high)
                }
            }
        }
    }

    private func backupSaves() {
        guard !isBackingUpSaves else { return }
        guard let url = OpenPanelHelper.pickURL(
            title: "Choose Destination Folder for Save Backup",
            canChooseFiles: false,
            canChooseDirectories: true,
            canCreateDirectories: true
        ) else { return }
        guard !isBackingUpSaves else { return }

        isBackingUpSaves = true
        backupMessage = nil
        backupGeneration &+= 1
        let generation = backupGeneration
        let target = game
        let targetGameID = game.id
        let resolvedSaveURL = saveSummary?.saveURL

        backupTask = Task.detached(priority: .userInitiated) {
            do {
                let saveURL = resolvedSaveURL ?? SaveAndLogInspector.resolveSaveURL(for: target)
                let dest = try SaveAndLogInspector.backupSaves(titleID: target.titleID, saveURL: saveURL, to: url)
                let message = "Backup created at \(dest.lastPathComponent)"
                await MainActor.run {
                    if backupGeneration == generation {
                        isBackingUpSaves = false
                        backupTask = nil
                    }
                    guard activeGameID == targetGameID,
                          isViewVisible,
                          backupGeneration == generation else { return }
                    backupMessage = ActionFeedback(message: message, isError: false)
                    AccessibilityAnnouncer.announce(message, priority: .medium)
                    NSWorkspace.shared.activateFileViewerSelecting([dest])
                }
            } catch {
                let message = "Backup failed: \(error.localizedDescription)"
                await MainActor.run {
                    if backupGeneration == generation {
                        isBackingUpSaves = false
                        backupTask = nil
                    }
                    guard activeGameID == targetGameID,
                          isViewVisible,
                          backupGeneration == generation else { return }
                    backupMessage = ActionFeedback(message: message, isError: true)
                    AccessibilityAnnouncer.announce(message, priority: .high)
                }
            }
        }
    }

    private func openOrCreateDirectory(_ url: URL) {
        try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        NSWorkspace.shared.open(url)
    }

    private func formatDuration(_ seconds: Double) -> String {
        let s = Int(seconds)
        if s < 60 { return "\(s)s" }
        let m = s / 60
        let rem = s % 60
        return "\(m)m \(rem)s"
    }
}
