# My Day add-ons for Home Assistant

**My Day relay**: reads your thermostats (and, if installed, the Personal Hydration Manager's water totals) from Home Assistant and sends them to your My Day dashboard, and applies the changes you make there. It only makes outgoing connections. Your relay secret is typed into the add-on's Configuration tab and is never stored in this repository.

## Add it

1. In Home Assistant: Settings → Add-ons → Add-on store → ⋮ (top right) → **Repositories**.
2. Add `https://github.com/kfjames/myday-ha-addon` and press **Add**.
3. Open **My Day relay** in the list, **Install**, then set `myday_url` and `relay_secret` in **Configuration**, **Start**, and turn on **Start on boot** and **Watchdog**.

New versions show up under Settings → Add-ons as an update (Add-on store → ⋮ → Check for updates).

The relay's source of truth lives with the My Day dashboard; this repository is the published copy that Home Assistant installs from.
