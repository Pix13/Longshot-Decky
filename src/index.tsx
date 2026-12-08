import { ButtonItem, ConfirmModal, DropdownItem, Field, PanelSection, PanelSectionRow, showModal, staticClasses } from "@decky/ui";
import { definePlugin, routerHook } from "@decky/api";
import { FaGamepad } from "react-icons/fa";
import {
  installLauncher,
  latestRelease,
  rollbackLauncher,
  setChannel,
  setProfile,
  short,
  toast,
  usePlugin,
  type Release,
} from "./api";
import { patchLibraryMenu } from "./menu";
import { Page } from "./page";
import { PAGE_ROUTE, openPage } from "./routes";
import { LAUNCHER_TILE, TILE, createLauncher, syncTile } from "./shortcuts";

const CHANNELS = [
  { data: "stable", label: "Stable releases" },
  { data: "nightly", label: "Nightly builds" },
];

// The install is a program downloaded and started here: it is confirmed with its tag and channel.
function confirmInstall(release: Release, then: () => Promise<void>) {
  showModal(
    <ConfirmModal
      strTitle={`Install Longshot Launcher ${release.tag}`}
      strDescription={
        `This downloads the AppImage from the ${release.channel} channel, checks the release's signed SHA256SUMS and the program's own --self-check before it replaces the launcher. ` +
        (release.channel === "nightly" ? "Nightly builds follow every change: they can break." : "")
      }
      strOKButtonText="Install"
      onOK={() => void then()}
    />,
  );
}

// The side panel: the launcher (version, channel, install and updates), the tile that starts it, and
// the way to the settings page.
function Content() {
  const { state, release, setRelease, busy, syncing, run } = usePlugin();

  if (!state) return <PanelSection><PanelSectionRow><Field label="Loading..." /></PanelSectionRow></PanelSection>;

  const wrongChannel = !!release && !release.error && release.channel !== state.channel;
  const update = !!release?.url && (!!release.update || wrongChannel);
  const tileMade = !!state.shortcut?.appid;

  const install = () =>
    run("Installing the launcher", async () => {
      const r = await installLauncher(release!.url, release!.tag, release!.sums, release!.sig);
      toast(r.ok ? `${short(release!.tag)} installed` : r.log || "failed");
    });

  return (
    <>
      <PanelSection>
        <PanelSectionRow>
          <Field
            label="Version"
            description={
              state.game_running ? "A game is running"
                : state.installed ? `Longshot Launcher on the ${state.channel} channel`
                : "The launcher builds Longshot from your own copy of the game"
            }
          >
            {state.installed ? short(state.launcher_version) || "installed" : "not installed"}
          </Field>
        </PanelSectionRow>
        <PanelSectionRow>
          <DropdownItem
            label="Channel"
            description="Nightly builds come after every change; stable ones are the releases"
            disabled={!!busy || state.game_running}
            rgOptions={CHANNELS}
            selectedOption={state.channel}
            onChange={(o) =>
              run("Channel", async () => {
                const r = await setChannel(String(o.data));
                if (!r.ok) toast(r.log || "failed");
                const rel = await latestRelease();
                setRelease(rel);
                toast(
                  rel.error ? `No connection: ${rel.error}`
                    : rel.url ? `The channel's newest is ${short(rel.tag)}: press Updates`
                    : "No release on that channel",
                );
              })
            }
          />
        </PanelSectionRow>
        {!state.installed ? (
          <PanelSectionRow>
            <ButtonItem
              layout="below"
              disabled={!!busy || !release?.url || !!release?.error}
              onClick={() => confirmInstall(release!, install)}
            >
              {busy === "Installing the launcher" ? "Installing..." : release?.url ? `Install ${short(release!.tag)}` : "No release found"}
            </ButtonItem>
          </PanelSectionRow>
        ) : (
          <PanelSectionRow>
            <ButtonItem
              layout="below"
              description={update ? `${short(release!.tag)} is out on the ${release!.channel} channel` : "Press to check the channel"}
              disabled={!!busy || (update && state.game_running)}
              onClick={() =>
                update
                  ? confirmInstall(release!, () => run("Updating the launcher", async () => {
                      const r = await installLauncher(release!.url, release!.tag, release!.sums, release!.sig);
                      toast(r.ok ? `${short(release!.tag)} installed` : r.log || "failed");
                    }))
                  : run("Check", async () => {
                      const r = await latestRelease();
                      toast(r.error ? `No connection: ${r.error}` : r.update ? `${short(r.tag)} is out` : "Up to date");
                    })
              }
            >
              {busy === "Updating the launcher" ? "Updating..." : busy === "Check" ? "Checking..." : update ? "Update" : "Updates"}
            </ButtonItem>
          </PanelSectionRow>
        )}
        {state.installed && state.rollback_available && (
          <PanelSectionRow>
            <ButtonItem
              layout="below"
              description="Puts the launcher kept beside this one back"
              disabled={!!busy || state.game_running}
              onClick={() =>
                showModal(
                  <ConfirmModal
                    strTitle="Roll back the launcher"
                    strDescription="Put the previous launcher back? The current one is replaced."
                    strOKButtonText="Roll back"
                    onOK={() =>
                      run("Rollback", async () => {
                        const r = await rollbackLauncher();
                        toast(r.log || (r.ok ? "rolled back" : "failed"));
                      })
                    }
                  />,
                )
              }
            >
              Roll back
            </ButtonItem>
          </PanelSectionRow>
        )}
        {release?.error && (
          <PanelSectionRow>
            <Field label="No connection to the release server" description={release.error} />
          </PanelSectionRow>
        )}
      </PanelSection>

      <PanelSection title="Longshot">
        <PanelSectionRow>
          <ButtonItem
            layout="below"
            description={
              !state.installed ? "Install the launcher first"
                : state.launcher_shortcut?.appid ? "In your Steam library: start it like any non-Steam app"
                : "A tile in your Steam library for the launcher, started like any non-Steam app"
            }
            disabled={!state.installed || !!busy}
            onClick={() =>
              run("Launcher", async () => {
                const r = await createLauncher(state);
                if (!r.ok) throw new Error(r.log || "failed");
                toast(r.log === "added to your Steam library"
                  ? `${LAUNCHER_TILE} added to your library: restart Steam if it is running`
                  : `${LAUNCHER_TILE} tile updated`);
              })
            }
          >
            {state.launcher_shortcut?.appid ? "Update the launcher tile" : "Create launcher tile"}
          </ButtonItem>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem
            layout="below"
            description={
              !state.installed ? "Install the launcher first"
                : !state.versions.length ? "Build a version in the launcher first"
                : !state.profile ? "Create a profile in the launcher first"
                : syncing ? "Adding to Steam..."
                : tileMade ? `In your library, on the ${state.channel} channel` : "A tile that plays your profile's version"
            }
            disabled={!state.installed || !state.versions.length || !state.profile || !!busy || syncing}
            onClick={() =>
              run("Steam", async () => {
                await syncTile(state);
                toast(`${TILE} is in your library: restart Steam if it is running`);
              })
            }
          >
            {tileMade ? "Refresh the Steam tile" : "Add to Steam"}
          </ButtonItem>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem
            layout="below"
            description={`${state.schema_count} launch options: graphics, audio, controls, gameplay, switches`}
            onClick={() => openPage()}
          >
            Settings
          </ButtonItem>
        </PanelSectionRow>
        {state.profiles.length > 1 && (
          <PanelSectionRow>
            <DropdownItem
              label="Profile"
              description="The profile the tile and the settings page use"
              disabled={!!busy || !!state.game_running}
              rgOptions={state.profiles.map((p) => ({ data: p.id, label: p.name }))}
              selectedOption={state.profile}
              onChange={(o) =>
                run("Profile", async () => {
                  const r = await setProfile(String(o.data));
                  if (!r.ok) toast(r.log || "failed");
                })
              }
            />
          </PanelSectionRow>
        )}
      </PanelSection>
    </>
  );
}

export default definePlugin(() => {
  routerHook.addRoute(PAGE_ROUTE, Page, { exact: true });
  const unpatchMenu = patchLibraryMenu();
  return {
    name: "Longshot",
    titleView: <div className={staticClasses.Title}>Longshot</div>,
    content: <Content />,
    icon: <FaGamepad />,
    onDismount() {
      unpatchMenu();
      routerHook.removeRoute(PAGE_ROUTE);
    },
  };
});
