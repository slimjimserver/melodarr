# Melodarr

<img src="frontend/icons/melodarr.svg" alt="Melodarr logo" width="96">

Melodarr is a self-hosted web app for discovering music and requesting it through Lidarr. People in your household can browse artists, ask for albums, and track their requests from their own accounts. Lidarr handles monitoring and downloads.

## Quick start

Start Melodarr with the included [Compose file](docker-compose.yml). It uses `slimjimserver/melodarr:latest`, serves the app on port `5056`, and stores its data in `./data`.

```sh
mkdir -p data
docker compose up -d
```

1. Open `http://<your-server>:5056` and create the owner account.
2. In **Settings → Services → Lidarr**, enter the hostname or IP, port, and API key. Use an address the Melodarr container can reach. Select **Test connection**, choose a root folder and request profiles, then save.
3. If you use Plex, sign in as the Plex server owner under **Settings → Services → Plex library** and select the music libraries to scan.
4. Open **Discover** to search for music, or share an invitation to give someone their own account.

The container runs as UID and GID `1000` by default. Make sure that user can write to `./data`, or set the Compose `user` to match your host.

The `latest` image tracks stable releases. Use `slimjimserver/melodarr:develop` to try features from the development branch. To update an existing install, run `docker compose pull` and then `docker compose up -d`.

## What you can do

- **Search and request.** Track matches show Plex availability, queue status and download progress when Melodarr knows the recording. Choose **Request** to find a release containing that exact recording. Open a status in **Requests** to see its progress and what may be holding it up.
- **Manage requests.** In **Requests**, choose the trash icon to delete one of your requests. Administrators can select multiple entries under **Settings → Requests**. Deleting a request leaves Lidarr, downloads and Plex media unchanged.
- **Customize Discover.** Choose **Customize** to move or hide sections, including individual recommendation rows. Your layout follows your account across devices. See pending album requests and albums recently added to Plex when those lists have items. Existing Plex libraries populate the new list as scans collect addition dates.
- **Recently added to Plex.** Select an album's cover or title to see its release group in Melodarr. Use **Open in Plexamp** (or **Open in Plex** when no Plexamp link is available) to play it externally. Albums without a release-group match show the player action only.
- **Explore an artist.** Open **Summary** for a Wikipedia biography and Deezer top tracks. You can request the album for a track that Melodarr has matched to MusicBrainz. **Similar artists** tries Last.fm, ListenBrainz, and Deezer in that order, moving to the next provider if one is unavailable or has no results.
- **Follow artists.** Select **Follow artist** on an artist page. **New from artists you follow** on Discover shows their albums, EPs, and singles from the past 90 days, newest first. Open a release in Plex, see an existing request, or request a missing release. Manage your follows from the same section. Each household member has their own list.
- **Find albums to request.** Discover uses artists you follow to find missing albums by similar artists. Albums you’ve already requested are excluded. **Similar to artists you follow** uses each artist’s three closest matches and names the followed artist beside each match. **Try something new** takes the three closest matches outside Lidarr for each follow. Each row shows up to 12 albums, offering one per artist before repeating an artist. Picks rotate daily at midnight UTC when enough eligible albums are available. Each listener gets a stable daily mix of recent releases and other catalog picks, with no duplicate albums between the two recommendation rows. Apple Music charts keep their own ordering.
- **Albums of the week.** Swipe through Deezer’s full US selection on Discover or choose **View all** to open a grid. Both views keep Deezer’s order and show every album matched to a MusicBrainz release group, including albums you’ve requested or already have. The **Albums of the week · Deezer** job refreshes the selection from Deezer’s public website every 24 hours. If MusicBrainz is busy, Melodarr keeps the last successful selection and retries matching with the saved Deezer list.
- **Browse charts.** **Popular albums right now** shows Apple Music’s US and Japan Top 100 album charts. Filter for recent releases or browse all matched albums you can request.
- **Find music from anime.** Search AnimeThemes for openings and endings and request their matched releases. Melodarr checks native titles and alternate Japanese readings and lists singles first. If the artist is missing, Melodarr ranks possible releases using the anime’s broadcast year and release country. These suggestions and guessed katakana spellings require review. When several recordings match, you can request a recommended release without confirming a specific recording. Users can suggest mappings for an administrator to review.
- **Browse your Plex library.** See which artists and releases are already in your selected libraries. Open matching music in Plex or Plexamp, and use a linked Plex account to sign in.

### Listening accounts

Discover uses your follows even if you haven’t linked a listening account. The **Similar artists** list on artist pages and the Discover rows use the same providers. To enable Last.fm as the first provider, an administrator adds a shared key under **Settings → Services → Last.fm**. The account that owns the key needs active Pro. [Last.fm’s API policy](https://support.last.fm/t/api-keys-will-require-pro-from-1st-december/121030)

### New releases from followed artists

Open **Following** on Discover to browse recent releases, upcoming releases or your artist list. Search by title or artist and filter releases by album, EP or single. Upcoming dates keep the precision MusicBrainz provides, and future releases are for browsing.

On Discover, swipe through **New from artists you follow** or use the previous and next buttons. With the carousel in focus, use the left and right arrow keys to move between releases. Older releases load as you reach the end. Queued albums and downloads update in place so you can keep browsing without losing your spot.

Each account can follow up to 500 artists and choose which releases to send to Lidarr. Melodarr checks MusicBrainz when the first person follows an artist and every 12 hours after that. It shares each catalog check across the household and keeps serving the last successful result if MusicBrainz is unavailable. Administrators can check the worker or run it under **Settings → Jobs & Cache**.

For Plex-linked accounts, the listening-history sync automatically follows artists listened to on at least five different UTC dates within the last 30 days (or the account’s 1–30 day preference under Profile → Settings → General), up to the same 500-artist total limit as manual follows. Only artists Melodarr can match to MusicBrainz are eligible. These follows work just like manual follows and stay in your list until you remove them. Once you unfollow an artist, listening history won't follow them again, but you can still follow them yourself.

The feed uses MusicBrainz’s original release-group date, so editions of the same album share one entry. A known future release appears when its date arrives. For a month-only date, Melodarr waits until the month is complete and includes it when the whole month falls inside the feed window.

For email or Web Push alerts, enable **New releases from followed artists** under your account’s **Notifications** and choose a configured delivery method. The first scan quietly fills your feed. Later checks can alert you to newly released albums, EPs, and singles with a confirmed day. Unfollowing removes an artist from your list immediately.

### Check system health

Administrators can open **Settings → Jobs & Cache** to check Plex and Lidarr scans, worker successes and retries, provider response times, recent notification deliveries and storage use. The page reads local data. Restarting Melodarr clears the live timing samples and in-memory worker outcomes. Saved delivery history and queued retries remain available.

Expand **Automatic workers** and choose **View queue** under **Anime theme matching** to see which artists are waiting, how many themes remain and when failed checks will retry. The queue updates every 10 seconds. Opening **Anime** on an artist’s page gives that artist’s pending checks priority. You can leave the page while matching continues.

## Rooms

A Room lets friends add songs to the queue playing on your Plex server. With a linked Plex account, start music in a compatible player with another song queued in **Up Next**. Open **Rooms**, choose **Start Room**, and share the invite link or QR code. Guests can join and request tracks with an optional display name.

Search for a song or artist to see matching Plex tracks first. Guests can add those tracks to the queue while the rest of the catalog loads.

The queue stays in sync with Plex. The host can reorder or remove upcoming songs in Melodarr and control playback from the Plex player. [Setup and supported player behavior](docs/rooms.md)

## Screenshots

![Discover with personalized album recommendations and the Apple Music chart](docs/screenshots/melodarr_discover_page.png)

![Ariana Grande’s artist page showing similar artists from ListenBrainz](docs/screenshots/melodarr_artist_page.png)

![Room guest view showing Now Playing, the upcoming queue, and track search](docs/screenshots/melodarr_rooms_guest_page.png)

<details>
<summary>Anime series and theme matching</summary>

![Re:Zero series page showing related anime and theme counts](docs/screenshots/melodarr_anime_series_page.png)

![Re:Zero openings and endings matched to music releases, with availability and search actions](docs/screenshots/melodarr_anime_themes_page.png)

</details>

## Automation API

Trusted clients can search the catalog, check whether a specific recording is in Plex, resolve its acquisition target, submit a recording request, or look up AnimeThemes series by MusicBrainz ID.

The instance API key is generated on first start. Copy it from **Settings → Services → Melodarr** and send it in the `X-Api-Key` header on supported routes under `/api/v1`. [API guide](docs/api.md) · [OpenAPI specification](docs/openapi.yaml)

## Configuration and backups

Configure service connections in the web interface. Melodarr uses the hosted MusicBrainz service by default. If you run a compatible WS2 server, set its address and request interval under **Settings → Services → MusicBrainz**.

The defaults below apply to the Docker setup.

| Variable | Docker default | Use |
| --- | --- | --- |
| `MELODARR_DATABASE` | `/app/data/melodarr.db` | SQLite database for accounts, requests, and queued work. |
| `MELODARR_CACHE_DATABASE` | `/app/data/cache/metadata.db` | Rebuildable metadata cache. |
| `MELODARR_SETTINGS` | `/app/data/settings.json` | Service configuration and credentials. |
| `MELODARR_ARTWORK_CACHE` | `/app/data/cache/artwork` | Downloaded artist and album artwork. |
| `MELODARR_SECRET_KEY_FILE` | `/app/data/session-secret.key` | Persistent session-signing key file. |
| `MELODARR_SECRET_KEY` | Generated and saved to the key file | Override the session-signing key. |
| `MELODARR_VAPID_PRIVATE_KEY_FILE` | `/app/data/vapid-private.pem` | Persistent Web Push key. |
| `MELODARR_AUTOMATION_API_KEY` | Generated and saved to `settings.json` | Override the instance API key with a secret of at least 32 characters. |
| `MELODARR_COOKIE_SECURE` | `false` | Set to `true` when serving Melodarr over HTTPS. |
| `MELODARR_VERSION` | Set by published builds | Version displayed in Settings. Local builds default to `development`. |

To back up a default Compose install, stop Melodarr cleanly with `docker compose stop`, then copy `./data`. Keep the database, settings, session-signing key, and Web Push key together.

To back up the database while Melodarr stays online, use SQLite's online backup API. Recent writes may still be in the write-ahead log (WAL), so do not make a raw copy of a live database.

## Build from source

```sh
docker build -t melodarr-local .
docker run --rm melodarr-local python -m unittest discover -s tests -t . -v
```

Local builds pull base images from Docker Hub. To use Amazon ECR Public for base images, as GitHub CI does, add `--build-arg BASE_IMAGE_REGISTRY=public.ecr.aws/docker/library` to `docker build`.

### Local development

Run these commands from the repository root with a Python virtual environment active and pnpm installed. CI uses Python 3.13, Node.js 22 and the pnpm version pinned in [frontend/package.json](frontend/package.json).

```sh
python -m pip install -r backend/requirements.txt
pnpm --dir frontend install --frozen-lockfile
pnpm --dir frontend run build
```

The [test fixtures](docs/development.md#verification) provide their own storage and server. To run Melodarr with your configured data, use `python -m backend.app`. Startup automatically upgrades existing databases. Back up the data directory before upgrading.

The local server listens on port `5056` by default. Set `PORT` to change it or `FLASK_DEBUG=1` to enable the development reloader. The existing `python backend/app.py` command also works.

Both the local server and Docker start background jobs in the web process so they share in-memory queues. Stop any separate `backend.worker` process before starting the app. Keep Gunicorn at one worker with multiple threads.

See [Development and migrations](docs/development.md) for the module layout and upgrade process.

## License

[GNU General Public License v3.0](LICENSE)
