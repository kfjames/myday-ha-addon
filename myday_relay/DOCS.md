# My Day relay

Reads your thermostats (and, if installed, the Personal Hydration Manager's water totals) from Home Assistant and sends them to My Day; when someone changes a thermostat or logs a drink in My Day, it applies it here (thermostats 50–90 °F only; drinks 1–50 oz; within 20 minutes of the request).

It only makes outgoing connections: nothing on your router is opened. It needs no access token: Home Assistant gives add-ons their own.

## Options
- **My Day address**: where My Day lives (default is yours).
- **Relay secret**: the same value as `HOME_RELAY_SECRET` in Netlify.
- **Interval**: seconds between updates (default 30).

Turn on **Start on boot** and **Watchdog**. The **Log** tab shows `sent N thermostat(s), M hydration profile(s)` every 30 seconds when it is working.
