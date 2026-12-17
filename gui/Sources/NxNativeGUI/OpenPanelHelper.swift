import AppKit
import NxNativeCore
import UniformTypeIdentifiers

/// Shared modal `NSOpenPanel` helpers for selecting files and folders across GUI views.
@MainActor
enum OpenPanelHelper {
    private static func makePanel(
        title: String? = nil,
        message: String? = nil,
        prompt: String? = nil,
        canChooseFiles: Bool,
        canChooseDirectories: Bool,
        allowsMultipleSelection: Bool = false,
        allowedContentTypes: [UTType] = [],
        canCreateDirectories: Bool = false,
        resolvesAliases: Bool = true,
        showsHiddenFiles: Bool = false
    ) -> NSOpenPanel {
        let panel = NSOpenPanel()
        if let title { panel.title = title }
        if let message { panel.message = message }
        if let prompt { panel.prompt = prompt }
        panel.canChooseFiles = canChooseFiles
        panel.canChooseDirectories = canChooseDirectories
        panel.allowsMultipleSelection = allowsMultipleSelection
        if !allowedContentTypes.isEmpty {
            panel.allowedContentTypes = allowedContentTypes
        }
        panel.canCreateDirectories = canCreateDirectories
        panel.resolvesAliases = resolvesAliases
        panel.showsHiddenFiles = showsHiddenFiles
        return panel
    }

    static func pickURL(
        title: String? = nil,
        message: String? = nil,
        prompt: String? = nil,
        canChooseFiles: Bool = false,
        canChooseDirectories: Bool = false,
        allowedContentTypes: [UTType] = [],
        canCreateDirectories: Bool = false,
        resolvesAliases: Bool = true,
        showsHiddenFiles: Bool = false
    ) -> URL? {
        let panel = makePanel(
            title: title,
            message: message,
            prompt: prompt,
            canChooseFiles: canChooseFiles,
            canChooseDirectories: canChooseDirectories,
            allowsMultipleSelection: false,
            allowedContentTypes: allowedContentTypes,
            canCreateDirectories: canCreateDirectories,
            resolvesAliases: resolvesAliases,
            showsHiddenFiles: showsHiddenFiles
        )
        guard panel.runModal() == .OK else { return nil }
        return panel.url
    }

    static func pickURLs(
        title: String? = nil,
        message: String? = nil,
        prompt: String? = nil,
        canChooseFiles: Bool = false,
        canChooseDirectories: Bool = false,
        allowsMultipleSelection: Bool = true,
        allowedContentTypes: [UTType] = [],
        canCreateDirectories: Bool = false,
        resolvesAliases: Bool = true,
        showsHiddenFiles: Bool = false
    ) -> [URL]? {
        let panel = makePanel(
            title: title,
            message: message,
            prompt: prompt,
            canChooseFiles: canChooseFiles,
            canChooseDirectories: canChooseDirectories,
            allowsMultipleSelection: allowsMultipleSelection,
            allowedContentTypes: allowedContentTypes,
            canCreateDirectories: canCreateDirectories,
            resolvesAliases: resolvesAliases,
            showsHiddenFiles: showsHiddenFiles
        )
        guard panel.runModal() == .OK else { return nil }
        return panel.urls
    }

    @discardableResult
    static func pickSourceAndRebuild(
        for game: GameBundle,
        state: AppState
    ) -> Bool {
        guard let url = pickURL(
            title: "Choose Source Folder or .nup File for \(game.name)",
            message: "Select the NSP/XCI folder, dump folder, existing build folder, or Switch 2 .nup file for \(game.name). nxnative will remember it for future rebuilds.",
            prompt: "Rebuild",
            canChooseFiles: true,
            canChooseDirectories: true
        ) else {
            return false
        }
        return state.rebuild(game, withInputPath: url.path)
    }

    static func pickLibraryFolder(
        title: String,
        state: AppState
    ) {
        if let url = pickURL(
            title: title,
            canChooseFiles: false,
            canChooseDirectories: true
        ) {
            state.addLibraryFolder(url)
        }
    }
}
