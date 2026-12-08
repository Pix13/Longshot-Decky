// The Longshot tile in Steam's library: it starts the launcher on the profile's version, made through
// SteamClient (only the frontend has it), with artwork from the launcher's own logo.
import { callable } from "@decky/api";
import type { State } from "./api";
import { getState, launchLauncher } from "./api";

const getIcon = callable<[], { icon: string }>("get_icon");
const setShortcut = callable<[appid: number, exe: string, options: string], void>("set_shortcut");
const setLauncherShortcut = callable<[appid: number], void>("set_launcher_shortcut");

const steam = () => (window as any).SteamClient;
const appStore = () => (window as any).appStore;
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

export const TILE = "Longshot";
// The launcher on its own (its window, no game): the tile Steam focuses when it starts it.
export const LAUNCHER_TILE = "Longshot Launcher";

// Quote a path for a launch option (Steam keeps it as one string).
const q = (path: string) => `"${path}"`;
const dirOf = (path: string) => path.slice(0, path.lastIndexOf("/")) || "/";

// The version the tile plays: the profile's, else the library's default, else the newest.
function versionOf(s: State): string {
  const profile = s.profiles.find((p) => p.id === s.profile);
  return (
    s.versions.find((v) => v.tag === profile?.version)?.id ||
    s.versions.find((v) => v.default)?.id ||
    s.versions[0]?.id ||
    ""
  );
}

export function tile(s: State): { exe: string; options: string; icon: string } {
  const version = versionOf(s);
  return {
    exe: q(s.launcher),
    options: `--play ${q(version)} --profile ${q(s.profile)} --launcher-home ${q(s.data_root)}`,
    icon: s.launcher,
  };
}

function exists(appid: number): boolean {
  return !!appid && !!appStore()?.GetAppOverviewByAppID(appid);
}

// A shortcut already in Steam with this name (one the settings lost, or made by hand): taken over
// instead of adding another.
function byName(name: string): number {
  const app = [...(appStore()?.allApps ?? [])].find(
    (a: any) => a.app_type === 1073741824 && a.display_name === name,
  );
  return app?.appid ?? 0;
}

function canvas(w: number, h: number, draw: (ctx: CanvasRenderingContext2D) => void): string {
  const c = document.createElement("canvas");
  c.width = w;
  c.height = h;
  draw(c.getContext("2d")!);
  return c.toDataURL("image/png").split(",")[1];
}

function cover(ctx: CanvasRenderingContext2D, img: HTMLImageElement, w: number, h: number, pad = 0) {
  const s = Math.max((w + 2 * pad) / img.width, (h + 2 * pad) / img.height);
  ctx.drawImage(img, (w - img.width * s) / 2, (h - img.height * s) / 2, img.width * s, img.height * s);
}

async function artwork(appid: number) {
  const { icon } = await getIcon();
  if (!icon) return;
  const img = new Image();
  img.src = `data:image/png;base64,${icon}`;
  try {
    await img.decode();
  } catch {
    return;
  }
  const art = {
    capsule: canvas(600, 900, (ctx) => {
      ctx.fillStyle = "#17110c";
      ctx.fillRect(0, 0, 600, 900);
      ctx.filter = "blur(12px) brightness(0.8)";
      cover(ctx, img, 600, 900, 24);
      ctx.filter = "none";
      ctx.drawImage(img, 70, 220, 460, 460);
    }),
    hero: canvas(1920, 620, (ctx) => {
      ctx.fillStyle = "#17110c";
      ctx.fillRect(0, 0, 1920, 620);
      ctx.filter = "blur(24px) brightness(0.8)";
      cover(ctx, img, 1920, 620);
      ctx.filter = "none";
      const s = Math.min(480 / img.width, 480 / img.height);
      ctx.drawImage(img, (1920 - img.width * s) / 2, (620 - img.height * s) / 2, img.width * s, img.height * s);
    }),
    wide: canvas(920, 430, (ctx) => {
      ctx.fillStyle = "#17110c";
      ctx.fillRect(0, 0, 920, 430);
      ctx.filter = "blur(12px) brightness(0.8)";
      cover(ctx, img, 920, 430, 24);
      ctx.filter = "none";
      ctx.drawImage(img, 310, 65, 300, 300);
    }),
  };
  await steam().Apps.SetCustomArtworkForApp(appid, art.capsule, "png", 0);
  await steam().Apps.SetCustomArtworkForApp(appid, art.hero, "png", 1);
  await steam().Apps.SetCustomArtworkForApp(appid, art.wide, "png", 3);
}

// Adds or updates the tile; returns its app id (0 when there is nothing to start).
export async function syncTile(s: State): Promise<number> {
  if (!s.installed || !s.profile || !versionOf(s)) return 0;
  const { exe, options } = tile(s);
  const known = s.shortcut?.appid ?? 0;
  let appid = exists(known) ? known : byName(TILE);
  const fresh = !appid;
  if (fresh) {
    appid = await steam().Apps.AddShortcut(TILE, exe, "", "");
    await sleep(500);
  }
  steam().Apps.SetShortcutName(appid, TILE);
  steam().Apps.SetShortcutExe(appid, exe);
  steam().Apps.SetShortcutLaunchOptions(appid, options);
  steam().Apps.SetShortcutIcon(appid, s.shortcut?.icon_path || s.launcher);
  if (fresh || s.shortcut?.art_version !== 1) await artwork(appid);
  await setShortcut(appid, exe, options);
  return appid;
}

// True when the tile is missing, or starts another version, profile or launcher.
export function needsSync(s: State): boolean {
  if (!s.installed || !s.profile || !s.versions.length) return false;
  const want = tile(s);
  const appid = s.shortcut?.appid ?? 0;
  return !exists(appid) || s.shortcut?.exe !== want.exe || s.shortcut?.options !== want.options;
}

// Opens the launcher through Steam, which brings its window to the front in Game Mode (gamescope follows
// the app Steam starts); a shortcut of its own carries no --play. Returns an error when Steam cannot.
export async function openLauncher(s: State): Promise<{ ok: boolean; log?: string }> {
  if (!s.installed) return { ok: false, log: "install the launcher first" };
  const api = steam()?.Apps;
  if (!api?.RunGame) return { ok: false, log: "steam api unavailable" };
  const exe = q(s.launcher);
  let appid = s.launcher_shortcut?.appid ?? 0;
  if (!exists(appid)) appid = byName(LAUNCHER_TILE);
  const fresh = !appid;
  if (fresh) appid = await api.AddShortcut(LAUNCHER_TILE, exe, "", "");
  api.SetShortcutName(appid, LAUNCHER_TILE);
  api.SetShortcutExe(appid, exe);
  api.SetShortcutStartDir(appid, q(dirOf(s.launcher)));
  api.SetShortcutLaunchOptions(appid, "");
  api.SetShortcutIcon(appid, s.shortcut?.icon_path || s.launcher);
  await setLauncherShortcut(appid);
  // A shortcut Steam has just been told about is not in its app store yet: RunGame on it starts nothing.
  for (let i = 0; i < 40 && !exists(appid); i++) await sleep(250);
  api.RunGame(String(appid), "", 0, 102);
  // Started by Steam: the launcher's window is gamescope's to show, and the plugin sees the process.
  for (let i = 0; i < 32; i++) {
    await sleep(250);
    if ((await getState()).launcher_running) return { ok: true };
  }
  // Steam did not start it (app info refused, AppError_9): started directly instead, window behind Steam.
  const r = await launchLauncher();
  return r.ok ? { ok: true, log: "started without Steam: its window can stay behind Steam" } : r;
}
