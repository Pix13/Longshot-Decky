// The Longshot tile's own menu in the library (the one on the Options button): an item above
// "Properties..." that opens the settings page. Whatever does not look as expected leaves the menu
// as it was: the page stays reachable from the plugin's panel.
import { MenuItem, afterPatch, fakeRenderComponent, findInReactTree, findModuleByExport } from "@decky/ui";
import { openPage } from "./routes";

const KEY = "longshot-settings";
let appid = 0;
export const setMenuApp = (id: number) => {
  appid = id;
};

function libraryMenu(): any {
  const module = findModuleByExport((e: any) => e?.toString?.().includes("().LibraryContextMenu"));
  const wrapper = module && Object.values(module).find((e: any) => e?.toString?.().includes("navigator:"));
  return wrapper ? fakeRenderComponent(wrapper as any)?.type : undefined;
}

// Returns what takes the item out again.
export function patchLibraryMenu(): () => void {
  try {
    const menu = libraryMenu();
    if (!menu?.prototype?.render) throw new Error("the library's menu was not found");
    const patch = afterPatch(menu.prototype, "render", function (this: any, _: any[], ret: any) {
      try {
        const items = ret?.props?.children;
        if (!appid || this.props?.overview?.appid !== appid) return ret;
        if (!Array.isArray(items) || items.some((i: any) => i?.key === KEY)) return ret;
        if ((this.GetTargetApps?.()?.length ?? 1) > 1) return ret;
        const properties = items.findIndex(
          (i: any) => !!i && !!findInReactTree(i, (x: any) => x?.props?.onSelected?.toString().includes("AppProperties")),
        );
        items.splice(
          properties < 0 ? items.length : properties,
          0,
          <MenuItem key={KEY} onSelected={() => openPage()}>
            Longshot settings...
          </MenuItem>,
        );
      } catch (e) {
        console.error("Longshot: the tile's menu", e);
      }
      return ret;
    });
    return () => patch.unpatch();
  } catch (e) {
    console.error("Longshot: no item in the library's menu", e);
    return () => {};
  }
}
