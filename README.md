# Longshot — the Decky plugin

[Longshot](https://longshot.magicbean.dev/) in Steam's Game Mode: its launcher from a channel you
choose (stable releases or nightlies), every launch option as a setting in the plugin, and a tile
that starts your profile's version.

The launcher builds Longshot from your own copy of the game and keeps the profiles, versions and
saves; this plugin drives it. It is not a copy of the launcher and needs one installed.

## Install

1. Install [Decky Loader](https://decky.xyz) and turn on its developer mode.
2. Download the latest `longshot-decky-v*-Decky.zip` from
   [Releases](https://github.com/Pix13/Longshot-Decky/releases).
3. Decky settings > Developer > Install Plugin from ZIP File.
4. In the plugin's panel: pick a channel, **Install** the launcher, then **Create launcher tile** and
   start the launcher from your Steam library like any non-Steam app; create a profile and build a
   version from your own copy of the game. **Add to Steam** puts the game's tile in your library;
   **Settings** holds the launch options.

## What it does

- **The launcher, on a channel.** Stable releases or nightlies, from
  [MagicBeanDev/LongshotLauncher](https://git.magicbean.dev/MagicBeanDev/LongshotLauncher): the
  download comes from the project's own hosts, its `SHA256SUMS` must carry the release's signature
  (ECDSA P-256, checked against the key in `assets/release-key.pem`), and the program must pass its
  own `--self-check`; only then does it replace the launcher, with the earlier one kept beside it for
  a rollback, and the channel written into the launcher's own settings so both follow the same one.
  A game must be closed to update.
- **Launch options as settings.** Every setting Longshot keeps in a profile's `settings.toml` —
  graphics, upscaling, frame generation, audio, controls and bindings, gameplay and cheats, the
  interface, the developer rows — is a row here, with the game's own labels, help and ranges, tab
  by tab. A row equal to the game's default has no line in the file, so a later Longshot's defaults
  reach a profile that never chose one. The game writes its settings whole when it saves: rows are
  read-only while a game runs.
- **Switches.** The profile's `longshot_env.txt` (`NAME=VALUE` lines the game reads at each start)
  is edited here too.
- **The launcher tile.** `Create launcher tile` puts the launcher itself in the library, on its own
  tile with the game's logo: it starts like any non-Steam app, and gamescope gives it the screen.
- **The tile.** `Add to Steam` makes one library entry that starts the launcher on the profile's
  version, with artwork composed from the game's logo, and an item in its library menu that
  opens this page.

It does not fetch the game, keys or firmware, and installs nothing else.

## Build

```sh
pnpm install
pnpm build     # dist/index.js, which Decky loads; strict TypeScript must stay clean
python3 tests/harness.py   # the backend against a fake Decky and a fake home
```

The settings' schema, `assets/settings.json`, is made from a Longshot checkout's system mods:

```sh
python3 tools/gen-settings.py --game ~/src/Longshot
```

Run it again after a Longshot update that adds or changes a setting: the schema names the commit
it was made from, and a row it has never heard of is a row the game has and the plugin does not.

By hand instead of the zip: copy `dist`, `assets`, `plugin.json`, `main.py` and `package.json` to
`~/homebrew/plugins/Longshot`, owned by root, then restart Decky.

The `*-Decky.zip` releases are made by [the release workflow](.github/workflows/release.yml) on
every tag: `pnpm build`, package, checksum, publish.

## Layout

| File | What it is |
|---|---|
| `main.py` | The root side: launcher install and rollback, channels, the profile's settings file and switches. |
| `src/index.tsx` | The side panel: version, channel, install and updates, the tile, the page. |
| `src/page.tsx` | The settings page: a tab per area, the rows, the profile, the switches. |
| `src/shortcuts.ts` | The Steam tile and its artwork (SteamClient is only in the frontend). |
| `src/menu.tsx` | The item in the tile's library menu. |
| `assets/settings.json` | The rows, from `tools/gen-settings.py`. |
| `assets/release-key.pem` | The launcher's release signing key, for the sums' signature. |
| `assets/icon.png` | The plugin's own icon. |
| `assets/longshot.png` | The game's logo, for the tiles' artwork. |

## Notes

- The settings are the profile's the launcher plays (its current one); the page's profile row
  switches it.
- A setting written here is read at the game's next start, like one in its own menu.
- The rows the PC fills in (output device, monitor, GPU, menu language, NFC tags) are kept as their
  number: the game has the list, not the plugin.
- Bindings are their Toggle column only; their pad and key inputs are the game's own Controls page.
- The stable channel installs the launcher the game's own download page hands out; the game's version
  (4.0) and the launcher's (2.0) are different numbers.
- A Quality tier (graphics' `quality_preset`) fills six rows under the file: those rows show the
  tier's value until you give one its own line.
- Longshot and the launcher are GPL-3.0-or-later (MagicBeanDev). This plugin is too.
