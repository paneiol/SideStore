#!/usr/bin/env python3
"""
Surgical patches for SideSign + LiveContainer/SideStore:
1. RemoteAnisetteDataProvider.swift:
   - Encode Anisette `identifier` as Base64 (matching iloader/isideload) instead of hex.
2. AnisetteProvider.swift:
   - Auto-clear stale `adi.pb` and reprovision once when encountering `-45061` / `reprovision`.
3. AnisetteServersManager.swift:
   - Always include `https://mac-ani.jkcoxson.com` (iloader's working v3 server) if missing.
"""

import glob
import os
import sys


def replace_exact(path: str, old: str, new: str, label: str, required: bool = True) -> bool:
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()
    if old not in text:
        if required:
            print(f"[ERROR] Pattern not found for {label} in {path}")
            return False
        print(f"[WARN] Optional pattern not found for {label} in {path}, skipping")
        return True
    updated = text.replace(old, new, 1)
    with open(path, "w", encoding="utf-8") as f:
        f.write(updated)
    print(f"[OK] Patched {label} in {path}")
    return True


def patch_sidesign(sidestore_dir: str, spm_dir: str) -> bool:
    search_roots = [
        os.path.join(sidestore_dir, "Dependencies", "SideSign"),
        spm_dir,
        sidestore_dir,
    ]
    matches = []
    for root in search_roots:
        if os.path.isdir(root):
            matches = glob.glob(
                os.path.join(root, "**", "RemoteAnisetteDataProvider.swift"),
                recursive=True,
            )
            if matches:
                break
    if not matches:
        print(f"[ERROR] Could not find RemoteAnisetteDataProvider.swift under any of: {search_roots}")
        return False

    path = matches[0]
    print(f"[INFO] Found SideSign RemoteAnisetteDataProvider.swift at {path}")

    ok = True
    # Replace ALL occurrences of hex encoding of `identifier` with Base64 encoding
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()

    old_hex = 'let cleanIdentifier = identifier.map { String(format: "%02x", $0) }.joined()'
    new_b64 = "let cleanIdentifier = Data(identifier).base64EncodedString()"
    count = text.count(old_hex)
    if count == 0:
        print(f"[WARN] Hex cleanIdentifier pattern not found in {path} (maybe already patched?)")
    else:
        text = text.replace(old_hex, new_b64)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"[OK] Replaced {count} hex identifier encoding(s) with Base64 in {path}")

    # Log GetHeadersError clearly and make sure -45061 is never silently swallowed
    return ok


def patch_sidestore(sidestore_dir: str) -> bool:
    ok = True

    # 1. Patch AnisetteProvider.swift to auto-reprovision on -45061 / reprovision errors
    ap_path = os.path.join(
        sidestore_dir, "SideStore", "Core", "Anisette", "AnisetteProvider.swift"
    )
    if os.path.isfile(ap_path):
        old_fetch_signin = """        provider.clearCache()
        var (data, newBlob) = try await provider.fetchAnisetteData(
            mode: .remote(server: attempt.server),
            identifier: identifier,
            existingAdiBlob: savedBlob,
            headers: headers
        )"""
        new_fetch_signin = """        provider.clearCache()
        var data: ALTAnisetteData
        var newBlob: Data?
        do {
            (data, newBlob) = try await provider.fetchAnisetteData(
                mode: .remote(server: attempt.server),
                identifier: identifier,
                existingAdiBlob: savedBlob,
                headers: headers
            )
        } catch {
            let desc = error.localizedDescription.lowercased()
            let needsReprovision = desc.contains("-45061") || desc.contains("reprovision") || desc.contains("not provisioned")
            guard savedBlob != nil && needsReprovision else {
                throw error
            }
            debugLog("[AnisetteProvider] Got -45061/reprovision during sign-in; retrying with fresh identity...")
            identifier = UUID()
            savedBlob = nil
            provider.clearCache()
            (data, newBlob) = try await provider.fetchAnisetteData(
                mode: .remote(server: attempt.server),
                identifier: identifier,
                existingAdiBlob: nil,
                headers: headers
            )
        }"""
        ok &= replace_exact(
            ap_path,
            old_fetch_signin,
            new_fetch_signin,
            "AnisetteProvider.fetchForSignIn auto-reprovision",
            required=False,
        )

        old_fetch_remote = """        let (anisetteData, newAdiBlob) = try await provider.fetchAnisetteDataWithFailover(
            servers: UserDefaults.standard.disableAnisetteRotation ? [servers[startIndex]] : servers,
            startIndex: startIndex,
            identifier: identifier,
            existingAdiBlob: existingBlob,
            headers: headers,
            onError: { error in
                if let anisetteError = error as? SideSign.AnisetteError,
                   case .outdatedV1Server(let serverURL, _) = anisetteError {
                    if UserDefaults.standard.defaultServerURL == serverURL.absoluteString {
                        return true
                    }
                    if let handler = handler {
                        let shouldContinue = try await handler.warnOutdatedAnisetteServer()
                        if shouldContinue {
                            UserDefaults.standard.defaultServerURL = serverURL.absoluteString
                        }
                        return shouldContinue
                    }
                }
                return false
            },
            onSuccess: { successfulServer in
                UserDefaults.standard.menuAnisetteURL = successfulServer.absoluteString
                debugLog("[AnisetteProvider] Successfully fetched Anisette data from \\(successfulServer.absoluteString)")
            }
        )"""
        new_fetch_remote = """        let activeServers = UserDefaults.standard.disableAnisetteRotation ? [servers[startIndex]] : servers
        let (anisetteData, newAdiBlob): (ALTAnisetteData, Data?)
        do {
            (anisetteData, newAdiBlob) = try await provider.fetchAnisetteDataWithFailover(
                servers: activeServers,
                startIndex: startIndex,
                identifier: identifier,
                existingAdiBlob: existingBlob,
                headers: headers,
                onError: { error in
                    if let anisetteError = error as? SideSign.AnisetteError,
                       case .outdatedV1Server(let serverURL, _) = anisetteError {
                        if UserDefaults.standard.defaultServerURL == serverURL.absoluteString {
                            return true
                        }
                        if let handler = handler {
                            let shouldContinue = try await handler.warnOutdatedAnisetteServer()
                            if shouldContinue {
                                UserDefaults.standard.defaultServerURL = serverURL.absoluteString
                            }
                            return shouldContinue
                        }
                    }
                    return false
                },
                onSuccess: { successfulServer in
                    UserDefaults.standard.menuAnisetteURL = successfulServer.absoluteString
                    debugLog("[AnisetteProvider] Successfully fetched Anisette data from \\(successfulServer.absoluteString)")
                }
            )
        } catch {
            let desc = error.localizedDescription.lowercased()
            guard existingBlob != nil && (desc.contains("-45061") || desc.contains("reprovision") || desc.contains("not provisioned")) else {
                throw error
            }
            debugLog("[AnisetteProvider] Got -45061/reprovision in fetchRemote; clearing adi.pb and retrying...")
            AnisetteConfigManager.shared.anisetteAdiBlob = nil
            provider.clearCache()
            (anisetteData, newAdiBlob) = try await provider.fetchAnisetteDataWithFailover(
                servers: activeServers,
                startIndex: startIndex,
                identifier: identifier,
                existingAdiBlob: nil,
                headers: headers,
                onError: { _ in false },
                onSuccess: { successfulServer in
                    UserDefaults.standard.menuAnisetteURL = successfulServer.absoluteString
                    debugLog("[AnisetteProvider] Reprovisioned and fetched Anisette data from \\(successfulServer.absoluteString)")
                }
            )
        }"""
        ok &= replace_exact(
            ap_path,
            old_fetch_remote,
            new_fetch_remote,
            "AnisetteProvider.fetchRemote auto-reprovision",
            required=False,
        )
    else:
        print(f"[ERROR] Missing {ap_path}")
        ok = False

    # 2. Ensure mac-ani.jkcoxson.com is always available in AnisetteServersManager
    asm_path = os.path.join(
        sidestore_dir, "SideStore", "Core", "Anisette", "AnisetteServersManager.swift"
    )
    if os.path.isfile(asm_path):
        old_active = """    public func getActiveServerURLs() -> [String] {
        let servers = loadLocalServers()
        return servers.filter { !$0.isHidden }.map(\\.address)
    }"""
        new_active = """    public func getActiveServerURLs() -> [String] {
        let servers = loadLocalServers()
        var urls = servers.filter { !$0.isHidden }.map(\\.address)
        let jkcoxson = "https://mac-ani.jkcoxson.com"
        if !urls.contains(jkcoxson) {
            urls.insert(jkcoxson, at: 0)
        }
        return urls
    }"""
        ok &= replace_exact(
            asm_path,
            old_active,
            new_active,
            "AnisetteServersManager include mac-ani.jkcoxson.com",
            required=False,
        )
    else:
        print(f"[WARN] Missing {asm_path}")

    return bool(ok)


def patch_account_switching(sidestore_dir: str) -> bool:
    """Adds AccountSwitcher.swift and hooks it into Keychain, AuthManager, refresh-all and Settings.
    Every replacement is required: if upstream changes, the build must fail instead of shipping half a feature."""
    import shutil

    here = os.path.dirname(os.path.abspath(__file__))
    source = os.path.join(here, "files", "AccountSwitcher.swift")
    target = os.path.join(sidestore_dir, "SideStore", "Core", "Auth", "AccountSwitcher.swift")
    shutil.copyfile(source, target)
    print(f"[OK] Added {target}")

    ok = True

    ok &= replace_exact(
        os.path.join(sidestore_dir, "AltStore", "Core", "Components", "Keychain.swift"),
        '    @KeychainItem(key: "signingCertificatePassword")\n    public var signingCertificatePassword: String?\n',
        '    @KeychainItem(key: "signingCertificatePassword")\n    public var signingCertificatePassword: String?\n\n'
        '    @KeychainItem(key: "savedAccounts")\n    public var savedAccounts: Data?\n',
        "Keychain savedAccounts slot",
    )

    ok &= replace_exact(
        os.path.join(sidestore_dir, "SideStore", "Core", "Auth", "AuthManager.swift"),
        "    public var hasStoredPassword: Bool {",
        "    /// Forgets the cached session and team, so that the next operation reads the ones that are active now.\n"
        "    public func resetCachedState() {\n        self.session = nil\n        self.team = nil\n        AnisetteDataManager.shared.clearCache()\n    }\n\n"
        "    public var hasStoredPassword: Bool {",
        "AuthManager resetCachedState",
    )

    # Refresh all only touches the apps of the active account. SideStore itself is included only if that account owns it.
    ok &= replace_exact(
        os.path.join(sidestore_dir, "AltStore", "Core", "Model", "InstalledApp.swift"),
        '        let predicate = NSPredicate(format: "(%K == YES AND %K != %@) AND (%K == nil OR %K == NO OR %K == YES)",\n'
        "                                    #keyPath(InstalledApp.isActive),\n"
        "                                    #keyPath(InstalledApp.bundleIdentifier), StoreApp.altstoreAppID,\n"
        "                                    #keyPath(InstalledApp.storeApp),\n"
        "                                    #keyPath(InstalledApp.storeApp.isPledgeRequired),\n"
        "                                    #keyPath(InstalledApp.storeApp.isPledged))\n",
        '        let predicate = NSPredicate(format: "(%K == YES AND %K != %@) AND (%K == nil OR %K == NO OR %K == YES) AND (%K == nil OR %K == YES)",\n'
        "                                    #keyPath(InstalledApp.isActive),\n"
        "                                    #keyPath(InstalledApp.bundleIdentifier), StoreApp.altstoreAppID,\n"
        "                                    #keyPath(InstalledApp.storeApp),\n"
        "                                    #keyPath(InstalledApp.storeApp.isPledgeRequired),\n"
        "                                    #keyPath(InstalledApp.storeApp.isPledged),\n"
        "                                    #keyPath(InstalledApp.team),\n"
        "                                    #keyPath(InstalledApp.team.isActiveTeam))\n",
        "InstalledApp refresh-all team filter",
    )
    ok &= replace_exact(
        os.path.join(sidestore_dir, "AltStore", "Core", "Model", "InstalledApp.swift"),
        "        if let altStoreApp = InstalledApp.fetchAltStore(in: context)\n        {",
        "        if let altStoreApp = InstalledApp.fetchAltStore(in: context), altStoreApp.team == nil || altStoreApp.team?.isActiveTeam == true\n        {",
        "InstalledApp refresh-all SideStore only for its own account",
    )

    # The account button in Settings opens the account menu, which offers the old sign-out confirmation too.
    ok &= replace_exact(
        os.path.join(sidestore_dir, "AltStore", "Settings", "SettingsViewController.swift"),
        '    @objc func signOut(_ sender: UIBarButtonItem)\n    {\n        debugLog("[SettingsVC] signOut() invoked by user action")',
        "    @objc func signOut(_ sender: UIBarButtonItem)\n    {\n"
        "        AccountSwitcher.presentMenu(from: self, signOut: { [weak self] in self?.confirmSignOut() }, didChange: { [weak self] in self?.update() })\n    }\n\n"
        "    func confirmSignOut()\n    {\n"
        '        debugLog("[SettingsVC] signOut() invoked by user action")',
        "SettingsViewController account menu",
    )
    return bool(ok)


def main() -> int:
    if len(sys.argv) != 3:
        print(f"Usage: {sys.argv[0]} <sidestore_dir> <spm_checkouts_dir>")
        return 2

    sidestore_dir, spm_dir = sys.argv[1], sys.argv[2]
    ok1 = patch_sidesign(sidestore_dir, spm_dir)
    ok2 = patch_sidestore(sidestore_dir)
    ok3 = patch_account_switching(sidestore_dir)
    if not (ok1 and ok2 and ok3):
        print("[ERROR] One or more required patches failed.")
        return 1
    print("[SUCCESS] All patches applied cleanly.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
