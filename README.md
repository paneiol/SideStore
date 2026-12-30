# Patched SideStore + LiveContainer Build

Builds **`LiveContainer+SideStore.ipa`** (and standalone **`SideStore-patched.ipa`**) on GitHub Actions (`xcode-27` / macOS) from `LiveContainer/SideStore` (`LiveContainerSupport` branch) + `LiveContainer/LiveContainer` (`main`) with three surgical fixes:

1. **Base64 `identifier` encoding (`SideSign` → `RemoteAnisetteDataProvider.swift`):** Fixes the bug where SideStore sends the Anisette `identifier` as lowercase hex instead of Base64 (matching `iloader`/`isideload`).
2. **Auto-reprovision on `-45061` (`SideStore` → `AnisetteProvider.swift`):** When a remote v3 server responds with `-45061` / `reprovision required`, clears stale `adi.pb` and retries once with a fresh identity instead of failing immediately with `HTTP status -1`.
3. **Include `https://mac-ani.jkcoxson.com` (`SideStore` → `AnisetteServersManager.swift`):** Ensures `iloader`'s working v3 Anisette server is always present in SideStore's server list.

## How to Build (Free, No Mac Needed)

1. Create a new empty repository on GitHub (public or private).
2. Push this folder (`sidestore-livecontainer-fixed`) to that repo:
   ```powershell
   cd "sidestore-livecontainer-fixed"
   git init
   git branch -M main
   git add .
   git commit -m "Initial patched SideStore + LiveContainer workflow"
   git remote add origin https://github.com/<YOUR_USER>/<YOUR_REPO>.git
   git push -u origin main
   ```
3. Open your repo on GitHub → **Actions** tab → click **Build Patched SideStore + LiveContainer** (it runs automatically on push, or click **Run workflow**).
4. When it finishes (~10–15 min), download **`LiveContainer+SideStore-patched.ipa`** from the **Artifacts** section and install it with **`iloader`**.
