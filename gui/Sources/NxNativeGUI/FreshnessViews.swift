import NxNativeCore
import SwiftUI

/// A high-contrast status capsule that maintains at least 4.5:1 text contrast in Light, Dark, and Increased Contrast modes (WCAG 2.2 SC 1.4.3).
struct StatusBadge: View {
    enum Tone: Sendable {
        case warning
        case success
        case danger
        case info
        case neutral
    }

    let text: String
    let tone: Tone

    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.colorSchemeContrast) private var colorSchemeContrast

    init(_ text: String, tone: Tone) {
        self.text = text
        self.tone = tone
    }

    var body: some View {
        let colors = palette
        Text(text)
            .font(.caption2.weight(.semibold))
            .foregroundStyle(colors.foreground)
            .padding(.horizontal, 6)
            .padding(.vertical, 2)
            .background(colors.background, in: Capsule())
            .overlay {
                if colorSchemeContrast == .increased || colorScheme == .dark {
                    Capsule()
                        .strokeBorder(
                            colors.foreground.opacity(colorSchemeContrast == .increased ? 0.45 : 0.18),
                            lineWidth: 1
                        )
                }
            }
    }

    private struct Palette {
        let foreground: Color
        let background: Color
    }

    private var palette: Palette {
        let highContrast = colorSchemeContrast == .increased
        switch (colorScheme, highContrast, tone) {
        // Light Mode (standard: >= 6.0:1, increased contrast: >= 8.7:1)
        case (.light, false, .warning):
            return Palette(foreground: .white, background: Color(.sRGB, red: 0.651, green: 0.275, blue: 0.000, opacity: 1)) // #A64600
        case (.light, false, .success):
            return Palette(foreground: .white, background: Color(.sRGB, red: 0.082, green: 0.431, blue: 0.188, opacity: 1)) // #156E30
        case (.light, false, .danger):
            return Palette(foreground: .white, background: Color(.sRGB, red: 0.722, green: 0.114, blue: 0.141, opacity: 1)) // #B81D24
        case (.light, false, .info):
            return Palette(foreground: .white, background: Color(.sRGB, red: 0.102, green: 0.337, blue: 0.690, opacity: 1)) // #1A56B0
        case (.light, false, .neutral):
            return Palette(
                foreground: Color(.sRGB, red: 0.122, green: 0.161, blue: 0.216, opacity: 1), // #1F2937
                background: Color(.sRGB, red: 0.898, green: 0.906, blue: 0.922, opacity: 1)  // #E5E7EB
            )

        case (.light, true, .warning):
            return Palette(foreground: .white, background: Color(.sRGB, red: 0.502, green: 0.204, blue: 0.000, opacity: 1)) // #803400
        case (.light, true, .success):
            return Palette(foreground: .white, background: Color(.sRGB, red: 0.055, green: 0.322, blue: 0.133, opacity: 1)) // #0E5222
        case (.light, true, .danger):
            return Palette(foreground: .white, background: Color(.sRGB, red: 0.580, green: 0.078, blue: 0.102, opacity: 1)) // #94141A
        case (.light, true, .info):
            return Palette(foreground: .white, background: Color(.sRGB, red: 0.071, green: 0.239, blue: 0.522, opacity: 1)) // #123D85
        case (.light, true, .neutral):
            return Palette(
                foreground: Color(.sRGB, red: 0.067, green: 0.094, blue: 0.153, opacity: 1), // #111827
                background: Color(.sRGB, red: 0.820, green: 0.835, blue: 0.859, opacity: 1)  // #D1D5DB
            )

        // Dark Mode (standard: >= 6.8:1, increased contrast: >= 9.2:1)
        case (_, false, .warning):
            return Palette(
                foreground: Color(.sRGB, red: 1.000, green: 0.953, blue: 0.878, opacity: 1), // #FFF3E0
                background: Color(.sRGB, red: 0.549, green: 0.231, blue: 0.000, opacity: 1)  // #8C3B00
            )
        case (_, false, .success):
            return Palette(
                foreground: Color(.sRGB, red: 0.902, green: 0.976, blue: 0.925, opacity: 1), // #E6F9EC
                background: Color(.sRGB, red: 0.078, green: 0.353, blue: 0.157, opacity: 1)  // #145A28
            )
        case (_, false, .danger):
            return Palette(
                foreground: Color(.sRGB, red: 1.000, green: 0.910, blue: 0.910, opacity: 1), // #FFE8E8
                background: Color(.sRGB, red: 0.620, green: 0.098, blue: 0.125, opacity: 1)  // #9E1920
            )
        case (_, false, .info):
            return Palette(
                foreground: Color(.sRGB, red: 0.910, green: 0.945, blue: 1.000, opacity: 1), // #E8F1FF
                background: Color(.sRGB, red: 0.102, green: 0.290, blue: 0.588, opacity: 1)  // #1A4A96
            )
        case (_, false, .neutral):
            return Palette(
                foreground: Color(.sRGB, red: 0.953, green: 0.957, blue: 0.965, opacity: 1), // #F3F4F6
                background: Color(.sRGB, red: 0.216, green: 0.255, blue: 0.318, opacity: 1)  // #374151
            )

        case (_, true, .warning):
            return Palette(foreground: .white, background: Color(.sRGB, red: 0.478, green: 0.196, blue: 0.000, opacity: 1)) // #7A3200
        case (_, true, .success):
            return Palette(foreground: .white, background: Color(.sRGB, red: 0.059, green: 0.302, blue: 0.129, opacity: 1)) // #0F4D21
        case (_, true, .danger):
            return Palette(foreground: .white, background: Color(.sRGB, red: 0.561, green: 0.078, blue: 0.102, opacity: 1)) // #8F141A
        case (_, true, .info):
            return Palette(foreground: .white, background: Color(.sRGB, red: 0.078, green: 0.239, blue: 0.502, opacity: 1)) // #143D80
        case (_, true, .neutral):
            return Palette(foreground: .white, background: Color(.sRGB, red: 0.169, green: 0.204, blue: 0.251, opacity: 1)) // #2B3440
        }
    }
}

/// Enforces at least a 24x24pt hit target on compact icon-only controls (WCAG 2.2 SC 2.5.8).
struct AccessibleIconTargetModifier: ViewModifier {
    func body(content: Content) -> some View {
        content
            .frame(minWidth: 24, minHeight: 24)
            .contentShape(Rectangle())
    }
}

extension View {
    func accessibleIconTarget() -> some View {
        modifier(AccessibleIconTargetModifier())
    }
}

/// A library card's corner badge for an app that is behind the checkout; none for an app that is current or has no stamps.
struct FreshnessBadge: View {
    let freshness: AppFreshness
    private let text: String
    private let urgent: Bool

    init?(_ freshness: AppFreshness) {
        switch freshness {
        case .shadersStale:
            text = "Rebuild"; urgent = true
        case .behind(let n):
            text = "\(n) behind"; urgent = false
        case .differentCommit:
            text = "Update"; urgent = false
        case .notInHistory:
            text = "Other branch"; urgent = false
        case .current, .unknown:
            return nil
        }
        self.freshness = freshness
    }

    var body: some View {
        StatusBadge(text, tone: urgent ? .warning : .neutral)
            .help(freshness.summary)
    }
}

/// The detail view's line saying how the app compares with the checkout.
struct FreshnessLine: View {
    let freshness: AppFreshness

    var body: some View {
        HStack(spacing: 6) {
            Image(systemName: icon)
                .foregroundStyle(color)
                .accessibilityHidden(true)
            Text(freshness.summary)
                .font(.caption)
                .foregroundStyle(.secondary)
        }
    }

    private var icon: String {
        switch freshness {
        case .current: return "checkmark.circle.fill"
        case .shadersStale: return "exclamationmark.triangle.fill"
        case .behind, .differentCommit, .notInHistory: return "clock.arrow.circlepath"
        case .unknown: return "questionmark.circle"
        }
    }

    private var color: Color {
        switch freshness {
        case .current: return .green
        case .shadersStale: return .orange
        case .behind, .differentCommit, .notInHistory, .unknown: return .secondary
        }
    }
}
