# Muskoka Blackout Tinting: website

Static one-page site with a PHP quote form for Muskoka Blackout Tinting (Braedon Haigh), 696 Muskoka Rd. N., Gravenhurst, ON.

- **Live site:** https://muskokablackouttinting.ca (cPanel). Pushing to `main` deploys it over FTPS.
- **Client editor:** Boost CMS at `/admin`. It lives only on the server, not in this repo.

## Deploying
`.github/workflows/deploy.yml` runs `tools/deploy.py`:

- **Push to `main`:** brings the client's live edits into git, then uploads only what changed. If the client and GitHub changed the same part of a page, it stops and uploads nothing.
- **Every night:** saves the client's live edits into git.
- **Actions > Deploy to cPanel (FTP) > Run workflow:** `dry-run`, `deploy`, `pull-only`, or `adopt-live` (use the live version of any file the deploy has no record of).

Always `git pull` before editing, because the deploy commits the client's edits here.

Settings (Settings > Secrets and variables > Actions):

| Name | Type | Value |
|---|---|---|
| `FTP_USER` | secret | cPanel FTP account |
| `FTP_PASSWORD` | secret | its password |
| `FTP_HOST` | variable | server name on the FTP certificate |
| `FTP_DIR` | variable | optional, default `public_html`; use `.` if the FTP account opens in the web root |

Never deployed: `config.php` (edit the form's mail settings on the server), `admin/`, `tools/`, `.github/` and this README.

Requires PHP 7.4+ with `mail()` enabled (cPanel default).

## Photo credits
- 3D vehicles (estimator): based on "Generic passenger car pack" (https://sketchfab.com/3d-models/generic-passenger-car-pack-20f9af9b8a404d5cb022ac6fe87f21f5) by Comrade1280 (https://sketchfab.com/comrade1280), licensed under CC BY 4.0 (http://creativecommons.org/licenses/by/4.0/). Split into sedan/pickup/SUV, recoloured and compressed (meshopt + WebP). Credit is shown in the site footer and must stay.
- Owner photos, logo and flyers: supplied by Muskoka Blackout Tinting.
- Tint installation photos: Pexels (photos 31154212, 10981670 residential, 8122150 storefront), free under the Pexels License.
