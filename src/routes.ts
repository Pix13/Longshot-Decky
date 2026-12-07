// Where the plugin's pages are in Steam's router, and the ways to open them.
import { Navigation } from "@decky/ui";

export const PAGE = "/longshot";
export const PAGE_ROUTE = `${PAGE}/:tab?`;

export const openPage = (tab = "") => {
  Navigation.Navigate(tab ? `${PAGE}/${tab}` : PAGE);
  Navigation.CloseSideMenus();
};
