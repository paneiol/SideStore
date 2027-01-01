//
//  AccountSwitcher.swift
//
//  Added by patches/patch_sidesign_and_sidestore.py. Lets SideStore keep several Apple accounts and switch between them.
//  SideStore itself only has one slot for the Apple ID, password, tokens and signing certificate, so the
//  switcher keeps a saved copy of each account and swaps the chosen one into those slots.
//

import UIKit
import CoreData

struct SavedAccount: Codable, Equatable {
    var teamIdentifier: String
    var teamName: String
    var appleID: String
    var password: String?
    var adsid: String?
    var xcodeToken: String?
    var certificate: Data?
    var certificatePassword: String?
}

enum AccountSwitcherError: LocalizedError {
    case unknownAccount

    var errorDescription: String? {
        switch self {
        case .unknownAccount: return NSLocalizedString("That account isn't saved.", comment: "")
        }
    }
}

@MainActor
final class AccountSwitcher {
    static let shared = AccountSwitcher()
    private init() {}

    // MARK: - Saved accounts

    func load() -> [SavedAccount] {
        guard let data = Keychain.shared.savedAccounts else { return [] }
        return (try? JSONDecoder().decode([SavedAccount].self, from: data)) ?? []
    }

    private func store(_ accounts: [SavedAccount]) {
        Keychain.shared.savedAccounts = try? JSONEncoder().encode(accounts)
    }

    func remove(teamIdentifier: String) {
        store(load().filter { $0.teamIdentifier != teamIdentifier })
    }

    /// Copies the account that is signed in now into the saved list (replacing its older copy).
    func saveCurrent() async {
        guard AuthManager.shared.isAuthenticated,
              let appleID = AuthManager.shared.currentAppleID,
              let team = try? await AuthManager.shared.getAuthenticatedTeam()
        else { return }

        let record = SavedAccount(
            teamIdentifier: team.identifier,
            teamName: team.name,
            appleID: appleID,
            password: AuthManager.shared.password,
            adsid: AuthManager.shared.adsid,
            xcodeToken: AuthManager.shared.xcodeToken,
            certificate: Keychain.shared.signingCertificate,
            certificatePassword: Keychain.shared.signingCertificatePassword
        )

        var accounts = load()
        if let index = accounts.firstIndex(where: { $0.teamIdentifier == record.teamIdentifier }) {
            accounts[index] = record
        } else {
            accounts.append(record)
        }
        store(accounts)
    }

    func currentTeamIdentifier() async -> String? {
        guard AuthManager.shared.isAuthenticated else { return nil }
        return try? await AuthManager.shared.getAuthenticatedTeam().identifier
    }

    // MARK: - Switching

    func switchTo(_ teamIdentifier: String) async throws {
        guard load().contains(where: { $0.teamIdentifier == teamIdentifier }) else {
            throw AccountSwitcherError.unknownAccount
        }
        if await currentTeamIdentifier() == teamIdentifier { return }

        // Keep the newest tokens of the account we are leaving.
        await saveCurrent()
        guard let target = load().first(where: { $0.teamIdentifier == teamIdentifier }) else {
            throw AccountSwitcherError.unknownAccount
        }

        AuthManager.shared.currentAppleID = target.appleID
        AuthManager.shared.password = target.password
        AuthManager.shared.adsid = target.adsid
        AuthManager.shared.xcodeToken = target.xcodeToken
        Keychain.shared.signingCertificate = target.certificate
        Keychain.shared.signingCertificatePassword = target.certificatePassword
        _ = try? CertificateManager.shared.loadActiveCertificate()

        try await activateInDatabase(teamIdentifier)
        AuthManager.shared.resetCachedState()
    }

    private func activateInDatabase(_ teamIdentifier: String) async throws {
        let context = DatabaseManager.shared.persistentContainer.newBackgroundContext()
        try await context.perform {
            let predicate = NSPredicate(format: "%K == %@", #keyPath(Team.identifier), teamIdentifier)
            guard let team = Team.first(satisfying: predicate, in: context) else {
                throw AccountSwitcherError.unknownAccount
            }

            for account in try context.fetch(Account.fetchRequest() as NSFetchRequest<Account>) {
                account.isActiveAccount = false
            }
            team.account.isActiveAccount = true

            for other in try context.fetch(Team.fetchRequest()) {
                other.isActiveTeam = false
            }
            team.isActiveTeam = true

            // Same rule as SignInOperation: only free accounts have the 3 active apps limit.
            let isSparseRestorePatched = ProcessInfo().sparseRestorePatched
            let isAppLimitDisabled = UserDefaults.standard.isAppLimitDisabled
            UserDefaults.standard.activeAppsLimit = nil
            if team.type == .free {
                if !isAppLimitDisabled && isSparseRestorePatched || isAppLimitDisabled && !isSparseRestorePatched {
                    UserDefaults.standard.activeAppsLimit = InstalledApp.freeAccountActiveAppsLimit
                }
            }

            try context.save()
        }

        await DatabaseManager.shared.viewContext.perform {
            DatabaseManager.shared.viewContext.processPendingChanges()
            DatabaseManager.shared.viewContext.refreshAllObjects()
        }
    }

    // MARK: - Refresh every account

    /// Refreshes the apps of each saved account in turn. The account that owns SideStore goes last, because
    /// refreshing SideStore quits it. So this ends on that account, not on the one that was active before.
    func refreshAllAccounts() async throws -> Int {
        await saveCurrent()
        let accounts = load()
        // This class runs on the main actor, which is the queue of the view context.
        let sideStoreTeam = InstalledApp.fetchAltStore(in: DatabaseManager.shared.viewContext)?.team?.identifier
        let ordered = accounts.filter { $0.teamIdentifier != sideStoreTeam }
            + accounts.filter { $0.teamIdentifier == sideStoreTeam }

        var refreshed = 0
        for account in ordered {
            try await switchTo(account.teamIdentifier)
            let apps = InstalledApp.fetchAppsForRefreshingAll(in: DatabaseManager.shared.viewContext)
            guard !apps.isEmpty else { continue }
            await refresh(apps)
            refreshed += 1
        }
        return refreshed
    }

    private func refresh(_ apps: [InstalledApp]) async {
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            let group = AppManager.shared.refresh(apps, presentingViewController: nil)
            group.completionHandler = { _ in continuation.resume() }
        }
    }

    // MARK: - Adding

    /// Signs in to another account. The current one is saved first, and put back if the sign-in fails or is cancelled.
    func addAccount(presenting viewController: UIViewController) async throws {
        await saveCurrent()
        let previous = await currentTeamIdentifier()

        // Empty slots, so that the sign-in asks for an Apple ID instead of reusing the current one.
        AuthManager.shared.currentAppleID = nil
        AuthManager.shared.password = nil
        AuthManager.shared.adsid = nil
        AuthManager.shared.xcodeToken = nil

        do {
            // AuthManager.signIn saves the new account when it succeeds.
            try await AuthManager.shared.signIn(presentingViewController: viewController)
        } catch {
            if let previous {
                try? await switchTo(previous, force: true)
            }
            throw error
        }
    }

    /// Like switchTo, but writes the saved slots even when the database still says that account is active.
    private func switchTo(_ teamIdentifier: String, force: Bool) async throws {
        guard force else { return try await switchTo(teamIdentifier) }
        guard let target = load().first(where: { $0.teamIdentifier == teamIdentifier }) else {
            throw AccountSwitcherError.unknownAccount
        }
        AuthManager.shared.currentAppleID = target.appleID
        AuthManager.shared.password = target.password
        AuthManager.shared.adsid = target.adsid
        AuthManager.shared.xcodeToken = target.xcodeToken
        Keychain.shared.signingCertificate = target.certificate
        Keychain.shared.signingCertificatePassword = target.certificatePassword
        _ = try? CertificateManager.shared.loadActiveCertificate()
        try await activateInDatabase(teamIdentifier)
        AuthManager.shared.resetCachedState()
    }

    // MARK: - Menu

    static func presentMenu(
        from viewController: UIViewController,
        signOut: @escaping () -> Void,
        didChange: @escaping () -> Void
    ) {
        Task { @MainActor in
            let switcher = AccountSwitcher.shared
            await switcher.saveCurrent()
            let current = await switcher.currentTeamIdentifier()
            let accounts = switcher.load()

            let sheet = UIAlertController(
                title: NSLocalizedString("Accounts", comment: ""),
                message: accounts.isEmpty ? NSLocalizedString("Only this account is saved so far.", comment: "") : nil,
                preferredStyle: .actionSheet
            )

            for account in accounts {
                let isCurrent = account.teamIdentifier == current
                let title = (isCurrent ? "✓ " : "") + account.appleID + " (" + account.teamName + ")"
                let action = UIAlertAction(title: title, style: .default) { _ in
                    guard !isCurrent else { return }
                    Task { @MainActor in
                        do { try await switcher.switchTo(account.teamIdentifier) } catch { present(error, from: viewController) }
                        didChange()
                    }
                }
                action.isEnabled = !isCurrent
                sheet.addAction(action)
            }

            sheet.addAction(UIAlertAction(title: NSLocalizedString("Add Account…", comment: ""), style: .default) { _ in
                Task { @MainActor in
                    do { try await switcher.addAccount(presenting: viewController) } catch is CancellationError {} catch { present(error, from: viewController) }
                    didChange()
                }
            })

            if accounts.count > 1 {
                sheet.addAction(UIAlertAction(title: NSLocalizedString("Refresh All Accounts", comment: ""), style: .default) { _ in
                    Task { @MainActor in
                        do {
                            let count = try await switcher.refreshAllAccounts()
                            let done = UIAlertController(
                                title: NSLocalizedString("Refreshed", comment: ""),
                                message: String(format: NSLocalizedString("Apps of %d accounts were refreshed.", comment: ""), count),
                                preferredStyle: .alert
                            )
                            done.addAction(UIAlertAction(title: NSLocalizedString("OK", comment: ""), style: .cancel))
                            viewController.present(done, animated: true)
                        } catch { present(error, from: viewController) }
                        didChange()
                    }
                })

                sheet.addAction(UIAlertAction(title: NSLocalizedString("Remove Saved Account…", comment: ""), style: .destructive) { _ in
                    presentRemoveMenu(from: viewController, current: current, didChange: didChange)
                })
            }

            sheet.addAction(UIAlertAction(title: NSLocalizedString("Sign Out…", comment: ""), style: .destructive) { _ in signOut() })
            sheet.addAction(UIAlertAction(title: NSLocalizedString("Cancel", comment: ""), style: .cancel))

            if let popover = sheet.popoverPresentationController {
                popover.sourceView = viewController.view
                popover.sourceRect = CGRect(x: viewController.view.bounds.midX, y: viewController.view.bounds.midY, width: 0, height: 0)
                popover.permittedArrowDirections = []
            }
            viewController.present(sheet, animated: true)
        }
    }

    private static func presentRemoveMenu(from viewController: UIViewController, current: String?, didChange: @escaping () -> Void) {
        let sheet = UIAlertController(
            title: NSLocalizedString("Remove Saved Account", comment: ""),
            message: NSLocalizedString("This only forgets the saved login. Its apps stay installed.", comment: ""),
            preferredStyle: .actionSheet
        )
        for account in AccountSwitcher.shared.load() where account.teamIdentifier != current {
            sheet.addAction(UIAlertAction(title: account.appleID, style: .destructive) { _ in
                AccountSwitcher.shared.remove(teamIdentifier: account.teamIdentifier)
                didChange()
            })
        }
        sheet.addAction(UIAlertAction(title: NSLocalizedString("Cancel", comment: ""), style: .cancel))
        if let popover = sheet.popoverPresentationController {
            popover.sourceView = viewController.view
            popover.sourceRect = CGRect(x: viewController.view.bounds.midX, y: viewController.view.bounds.midY, width: 0, height: 0)
            popover.permittedArrowDirections = []
        }
        viewController.present(sheet, animated: true)
    }

    private static func present(_ error: Error, from viewController: UIViewController) {
        let alert = UIAlertController(
            title: NSLocalizedString("Account Error", comment: ""),
            message: error.localizedDescription,
            preferredStyle: .alert
        )
        alert.addAction(UIAlertAction(title: NSLocalizedString("OK", comment: ""), style: .cancel))
        viewController.present(alert, animated: true)
    }
}
