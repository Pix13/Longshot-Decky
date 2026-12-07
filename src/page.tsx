// The settings page: every launch option Longshot keeps in a profile's settings.toml, tab by tab
// as the game's own menu has them, and the profile's longshot_env.txt switches. The game writes
// the file whole, so a game must be closed while a row changes.
import {
  DialogBody,
  DialogButton,
  DialogControlsSection,
  DialogControlsSectionHeader,
  DropdownItem,
  Field,
  SliderField,
  Tabs,
  TextField,
  ToggleField,
  useParams,
  ConfirmModal,
  showModal,
} from "@decky/ui";
import { ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { FaTrash } from "react-icons/fa";
import {
  Result,
  Schema,
  SettingRow,
  SettingsState,
  getSchema,
  getSettings,
  resetMod,
  resetSettings,
  setEnv,
  setProfile,
  setSetting,
  toast,
} from "./api";

const Screen = ({ children }: { children: ReactNode }) => (
  <div style={{ marginTop: "var(--basicui-header-height, 40px)", height: "calc(100% - var(--basicui-header-height, 40px))" }}>
    {children}
  </div>
);
const Scroll = ({ children }: { children: ReactNode }) => (
  <div style={{ height: "100%", overflowY: "auto", padding: "0 2.8vw 2em", boxSizing: "border-box" }}>
    <DialogBody>{children}</DialogBody>
  </div>
);

// The row a `shownIf` names: one of its mod's, or another system mod's as `system/<name>:<key>`.
function isOn(rows: SettingRow[], values: SettingsState["values"], shownIf: string): boolean {
  const i = shownIf.indexOf(":");
  const mod = i >= 0 ? shownIf.slice(0, i) : "";
  const key = i >= 0 ? shownIf.slice(i + 1) : shownIf;
  const own = rows.find((r) => r.key === key && (!mod || r.mod === mod));
  if (!own) return true;
  const v = values[`${own.mod}|${own.key}`];
  return typeof v === "boolean" ? v : typeof v === "number" ? v !== 0 : !!v;
}

function ordered(rows: SettingRow[]): SettingRow[] {
  const out = [...rows].sort((a, b) => a.order - b.order || a.label.localeCompare(b.label));
  for (const r of rows) {
    const at = out.indexOf(r);
    if (r.after && out.some((x) => x.key === r.after)) {
      out.splice(at, 1);
      out.splice(out.findIndex((x) => x.key === r.after) + 1, 0, r);
    }
    if (r.before && out.some((x) => x.key === r.before)) {
      out.splice(out.indexOf(r), 1);
      out.splice(out.findIndex((x) => x.key === r.before), 0, r);
    }
  }
  return out;
}

export function Page() {
  const asked = useParams<{ tab?: string }>().tab;
  const [schema, setSchema] = useState<Schema | null>(null);
  const [state, setState] = useState<SettingsState | null>(null);
  const [tab, setTab] = useState(asked || "graphics");
  const [busy, setBusy] = useState("");
  const [newName, setNewName] = useState("");
  const [newValue, setNewValue] = useState("");
  const timers = useRef<Record<string, ReturnType<typeof setTimeout>>>({});

  const load = useCallback(async () => {
    try {
      setState(await getSettings());
    } catch (e) {
      toast(String(e), "Settings");
    }
  }, []);

  useEffect(() => {
    getSchema()
      .then((s) => {
        setSchema(s);
        setTab((t) => (s.tabs.some((x) => x.id === t) ? t : (s.tabs[0]?.id ?? t)));
      })
      .catch((e) => toast(String(e), "Settings"));
    load();
  }, [load]);

  // A route that names another tab (the library menu's items) lands on it.
  useEffect(() => {
    if (asked) setTab(asked);
  }, [asked]);

  // The profile can move in the launcher while this page is open: each tab is read again on arrival.
  useEffect(() => {
    load();
  }, [tab, load]);

  const write = async (what: string, work: () => Promise<Result>) => {
    setBusy(what);
    try {
      const r = await work();
      if (!r.ok) toast(r.log || "failed", what);
    } catch (e) {
      toast(String(e), what);
    }
    setBusy("");
    await load();
  };

  // A slider's changes come many a second: one write when they settle.
  const later = (key: string, work: () => Promise<Result>) => {
    clearTimeout(timers.current[key]);
    timers.current[key] = setTimeout(() => write(key, work), 250);
  };

  const set = (row: SettingRow, value: boolean | number | string) =>
    write(row.label, () => setSetting(row.mod, row.key, value));

  const confirm = (title: string, text: string, work: () => Promise<Result>) =>
    showModal(
      <ConfirmModal
        strTitle={title}
        strDescription={text}
        strOKButtonText="Reset"
        onOK={() => write(title, work)}
      />,
    );

  const rows = schema?.settings ?? [];
  const values = state?.values ?? {};
  const disabled = !!busy || !!state?.game_running;

  const tabRows = useMemo(() => rows.filter((r) => r.tab === tab), [rows, tab]);

  if (!schema || !state)
    return (
      <Screen>
        <Scroll>
          <Field label="Loading..." />
        </Scroll>
      </Screen>
    );

  const render = (row: SettingRow) => {
    const value = values[`${row.mod}|${row.key}`];
    const hidden = row.shownIf && !isOn(rows, values, row.shownIf);
    if (hidden) return null;
    const description = (
      <>
        {row.help}
        {row.restart ? " After a restart." : ""}
      </>
    );
    const label = row.restart ? `${row.label} (after a restart)` : row.label;
    if (row.kind === "toggle" || row.kind === "binding") {
      return (
        <ToggleField key={row.key} label={label} description={description} checked={!!value}
          disabled={disabled} onChange={(on) => set(row, on)} />
      );
    }
    if (row.kind === "slider" || row.kind === "number") {
      return (
        <SliderField key={row.key} label={label} description={description} value={Number(value)}
          min={row.min ?? 0} max={row.max ?? 100} step={row.step || 1} showValue
          valueSuffix={row.unit || undefined} disabled={disabled}
          onChange={(n) => later(row.key, () => setSetting(row.mod, row.key, n))} />
      );
    }
    if (row.codec === "size") {
      // A size, typed (Output resolution's own value; it is what the game keeps).
      return (
        <TextField key={row.key} label={label} description={<>{description} A size, &lt;width&gt;x&lt;height&gt;.</>}
          disabled={disabled} value={String(value ?? "")}
          onBlur={(e) => {
            const raw = (e.target as HTMLInputElement).value;
            if (raw !== String(value)) set(row, raw);
          }} />
      );
    }
    if (row.kind === "choice" && row.options?.length && (row.names?.length || !row.choicesFrom)) {
      return (
        <DropdownItem key={row.key} label={label} description={description} disabled={disabled}
          rgOptions={row.options.map((o, i) => ({ data: i, label: o }))}
          selectedOption={Number(value)}
          onChange={(o) => set(row, Number(o.data))} />
      );
    }
    if (row.kind === "choice") {
      // A list the PC fills in (devices, sizes): its number, typed.
      return (
        <TextField key={row.key} label={label}
          description={<>{description} The value as the game keeps it{row.choicesFrom ? ` (its ${row.choicesFrom} list's number)` : ""}.</>}
          disabled={disabled} value={String(value ?? "")} mustBeNumeric
          onBlur={(e) => {
            const n = Number((e.target as HTMLInputElement).value);
            if (n !== Number(value)) set(row, n);
          }} />
      );
    }
    return (
      <TextField key={row.key} label={label} description={description} disabled={disabled}
        value={String(value ?? "")}
        onBlur={(e) => {
          const raw = (e.target as HTMLInputElement).value;
          if (raw !== String(value)) set(row, raw);
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter") (e.target as HTMLInputElement).blur();
        }} />
    );
  };

  const sections = [...new Set(tabRows.map((r) => r.section))];
  const envRows = Object.entries(state.env);

  return (
    <Screen>
      <Tabs
        activeTab={tab}
        onShowTab={setTab}
        tabs={[
          ...schema.tabs.map((t) => ({ id: t.id, title: t.title, content: [] as ReactNode[] })),
          { id: "switches", title: "Switches", content: [] as ReactNode[] },
        ].map((t) => ({
          ...t,
          content: (
            <Scroll>
              {t.id !== "switches" && (
                <DialogControlsSection>
                  <Field
                    label={state.game_running ? "A game is running: close it to change a row" : "This profile's settings"}
                    description={
                      state.game_running
                        ? "The game writes its settings whole when it saves, a change made meanwhile would be lost"
                        : "Rows are the game's own launch options, saved in the profile's settings file"
                    }
                    focusable
                  />
                  {state.profile && state.profiles.length > 0 && (
                    <DropdownItem
                      label="Profile"
                      description="The profile the tile and the launcher play"
                      disabled={!!busy || state.game_running}
                      rgOptions={state.profiles.map((p) => ({ data: p.id, label: p.name }))}
                      selectedOption={state.profile}
                      onChange={(o) => write("Profile", () => setProfile(String(o.data)))}
                    />
                  )}
                  {!state.profile && <Field label="No profile" description="Create one in the launcher" focusable />}
                  <DialogButton disabled={disabled}
                    onClick={() => confirm("Reset every setting", "Every row of this profile goes back to the game's default?", () => resetSettings())}>
                    Reset every setting of this profile
                  </DialogButton>
                </DialogControlsSection>
              )}
              {t.id === "switches" ? (
                <DialogControlsSection>
                  <DialogControlsSectionHeader>longshot_env.txt</DialogControlsSectionHeader>
                  <Field
                    label="Switches for this profile"
                    description="NAME=VALUE lines the game reads at each start (RX_, HOS_, LONGSHOT_, EDEN_, NVN_, SDL_). They win over a row while they are here."
                    focusable
                  />
                  {envRows.map(([name, value]) => (
                    <TextField key={name} label={name} description="The value as longshot_env.txt keeps it"
                      disabled={disabled} value={value} defaultValue={value}
                      onBlur={(e) => {
                        const raw = (e.target as HTMLInputElement).value.trim();
                        if (raw !== value) write(name, () => setEnv(name, raw));
                      }}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") (e.target as HTMLInputElement).blur();
                      }}>
                      <DialogButton style={{ minWidth: "3em" }} disabled={disabled}
                        onClick={() => write(name, () => setEnv(name, ""))}>
                        <FaTrash />
                      </DialogButton>
                    </TextField>
                  ))}
                  <Field label="Add a switch" description="The game only reads the names above; an unknown one is skipped">
                    <div style={{ display: "flex", gap: "0.5em" }}>
                      <TextField placeholder="RX_VK_MESH_SHADERS" value={newName} onChange={(e) => setNewName(e.target.value)} />
                      <TextField placeholder="compute" value={newValue} onChange={(e) => setNewValue(e.target.value)} />
                      <DialogButton disabled={disabled || !newName}
                        onClick={() => write(newName, async () => {
                          const r = await setEnv(newName.toUpperCase(), newValue);
                          if (r.ok) setNewName(""), setNewValue("");
                          return r;
                        })}>
                        Add
                      </DialogButton>
                    </div>
                  </Field>
                </DialogControlsSection>
              ) : (
                <>
                  {sections.map((section) => (
                    <DialogControlsSection key={section || "top"}>
                      {section && <DialogControlsSectionHeader>{section}</DialogControlsSectionHeader>}
                      {ordered(tabRows.filter((r) => r.section === section)).map(render)}
                    </DialogControlsSection>
                  ))}
                  <DialogControlsSection>
                    <DialogButton disabled={disabled}
                      onClick={() => confirm("Reset this tab", "Every row of this tab goes back to the game's default?", async () => {
                        for (const mod of [...new Set(tabRows.map((r) => r.mod))]) {
                          const r = await resetMod(mod);
                          if (!r.ok) return r;
                        }
                        return { ok: true };
                      })}>
                      Reset this tab to the game's defaults
                    </DialogButton>
                    <Field label="Schema" description={schema.source} focusable />
                  </DialogControlsSection>
                </>
              )}
            </Scroll>
          ),
        }))}
      />
    </Screen>
  );
}
