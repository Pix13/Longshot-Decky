// What the plugin's panel and its page share: the backend's calls, the state they show and the
// tile that starts Longshot.
import { callable, toaster } from "@decky/api";
import { useEffect, useState } from "react";
import { needsSync, syncTile } from "./shortcuts";
import { setMenuApp } from "./menu";

/** One row of assets/settings.json: a setting's declaration, as the game's own menu has it. */
export interface SettingRow {
  mod: string;
  key: string;
  kind: "toggle" | "choice" | "slider" | "number" | "text" | "keybind" | "binding";
  tab: string;
  section: string;
  order: number;
  after: string;
  before: string;
  label: string;
  help: string;
  restart: boolean;
  codec: string;
  first: number;
  choicesFrom: string;
  shownIf: string;
  default: boolean | number | string;
  options?: string[];
  names?: string[];
  min?: number;
  max?: number;
  step?: number;
  unit?: string;
}

export interface Schema {
  v: number;
  source: string;
  tabs: { id: string; title: string }[];
  settings: SettingRow[];
}

export interface Profile {
  id: string;
  name: string;
  color: string;
  version: string;
  game: string;
}

export interface Version {
  id: string;
  tag: string;
  channel: string;
  default: boolean;
}

export interface State {
  installed: boolean;
  launcher_version: string;
  channel: "stable" | "nightly";
  launcher: string;
  runner: string;
  data_root: string;
  profiles: Profile[];
  profile: string;
  versions: Version[];
  game_running: boolean;
  launcher_running: boolean;
  rollback_available: boolean;
  plugin_version: string;
  schema_source: string;
  schema_count: number;
  home: string;
  shortcut?: { appid?: number; exe?: string; options?: string; art_version?: number; icon_path?: string };
  launcher_shortcut?: { appid?: number };
  tile_icon: string;
}

export interface Release {
  channel: string;
  tag: string;
  url: string;
  sums: string;
  sig: string;
  update: boolean;
  error?: string;
}

export interface Result {
  ok: boolean;
  log?: string;
}

export interface SettingsState {
  profile: string;
  profiles: Profile[];
  values: Record<string, boolean | number | string>;
  env: Record<string, string>;
  game_running: boolean;
  settings_file: string;
}

export interface Icon {
  icon: string;
}

const readState = callable<[], State>("get_state");
export const getState = async () => {
  const s = await readState();
  setMenuApp(s.shortcut?.appid ?? 0);
  return s;
};
export const latestRelease = callable<[], Release>("latest_release");
export const setChannel = callable<[channel: string], Result>("set_channel");
export const installLauncher = callable<[url: string, tag: string, sumsUrl: string, sigUrl: string], Result>("install_launcher");
export const rollbackLauncher = callable<[], Result>("rollback_launcher");
export const launchLauncher = callable<[], Result>("launch");
export const getSchema = callable<[], Schema>("get_schema");
export const getSettings = callable<[], SettingsState>("get_settings");
export const setSetting = callable<[mod: string, key: string, value: boolean | number | string], Result>("set_setting");
export const resetMod = callable<[mod: string], Result>("reset_mod");
export const resetSettings = callable<[], Result>("reset_settings");
export const setEnv = callable<[name: string, value: string], Result>("set_env");
export const setProfile = callable<[profileId: string], Result>("set_profile");
export const getIcon = callable<[], Icon>("get_icon");

export const toast = (body: string, title = "Longshot") => toaster.toast({ title, body });
export const short = (tag: string) => tag.replace(/^LongshotLauncher-/, "").replace(/^nightly-/, "nightly ");

// The plugin's state for a view: read when the view opens, and again after each action.
export function usePlugin() {
  const [state, setState] = useState<State | null>(null);
  const [release, setRelease] = useState<Release | null>(null);
  const [busy, setBusy] = useState("");
  const [syncing, setSyncing] = useState(false);

  const refresh = async () => {
    const s = await getState();
    setState(s);
    if (needsSync(s) && !syncing) {
      setSyncing(true);
      try {
        await syncTile(s);
      } finally {
        setSyncing(false);
      }
      setState(await getState());
    }
  };
  useEffect(() => {
    refresh().catch((e) => console.error("Longshot: state", e));
    latestRelease()
      .then(setRelease)
      .catch((e) => console.error("Longshot: releases", e));
  }, []);

  const run = async (what: string, work: () => Promise<void>) => {
    setBusy(what);
    try {
      await work();
    } catch (e) {
      toast(String(e), what);
    }
    setBusy("");
    try {
      await refresh();
    } catch (e) {
      toast(String(e), what);
    }
  };

  return { state, release, setRelease, busy, syncing, refresh, run };
}

export type PluginView = ReturnType<typeof usePlugin>;
