# Integrations

Connect the app to Home Assistant, Spoolman, notification services, MQTT, smart plugs and model sites.

For AI tools, see [MCP](mcp.md). For scripts, see [the API](api.md). Printer, AMS and Obico setup are in [Printing](printing.md).

## Home Assistant

The connection works in two directions, and you can use either one or both:

- The app publishes your printers to Home Assistant over MQTT.
- The app reads Home Assistant entities, such as a door or smoke sensor, and reacts to them.

Both are set up under **Settings > Printer > Home Assistant**. Nothing is sent until you save settings there.

### Show your printers in Home Assistant

1. Set up an MQTT broker, such as the Mosquitto add-on, and turn on MQTT discovery in Home Assistant.
2. Under **Publish to HA (MQTT)**, enter the **Broker URL**, **User** and **Password**.
3. Press **Test connection**, then save.

Each printer appears as a device with:

- sensors for state, progress, time remaining, layer, nozzle and bed temperature, current job, last result and queue length
- a **Printing** binary sensor
- a camera that refreshes about every 30 seconds
- **Pause**, **Resume** and **Stop** buttons

To make the buttons work, choose a user under **HA acts as**. That user needs permission to control the printer. Without one, commands from Home Assistant are blocked.

Anyone who can publish to the `tdmm/#` topics on your broker can pause or stop a print. Put a password on the broker, use TLS if it is reachable from outside your network, and never leave it open.

### Let Home Assistant sensors control the queue

1. In Home Assistant, open your user profile and create a long-lived access token.
2. Under **Read from HA (REST)**, enter the **Home Assistant URL** and **Token**, then save.
3. Under **Linked entities**, add a link. Pick the entity, a printer or **All printers**, and a role.
4. Turn on **Has alert condition** and say when it should fire.
5. Choose **Hold queue** to stop new prints from starting, **Pause print** to also pause the running one, or both.

The app checks linked entities every 15 seconds. **Pause print** uses the **HA acts as** user and is off unless you turn it on.

If Home Assistant can't be reached, the holds expire after about a minute and the queue carries on. Don't rely on this as your only fire or safety protection.

A link with the **Energy (kWh)** role must name one printer. The app uses it to record how much energy each print used. Set your electricity price to see [what it cost](printing.md#history-and-costs).

## Spoolman

The app tracks spools on its own. Connect Spoolman if you also want your usage and AMS locations kept there.

1. Open **Settings > General > Spoolman**.
2. Enter the **Server URL**.
3. Choose a **Mode**.
4. Press **Test connection**, then save.
5. On the **Spools** page, use **Link to Spoolman** on each spool you want to sync.

| Mode | What happens |
| --- | --- |
| **Off** | Nothing is sent or read. |
| **Mirror** | Usage and AMS locations are sent to Spoolman. The weights in this app win. |
| **Spoolman authoritative** | Same as Mirror, but Spoolman's remaining weight overwrites the weight here. |

Members can link and unlink their own spools. Changing the Spoolman settings, **Test connection** and **Sync now** need the permission to change settings.

**Sync now** runs a sync right away. If Spoolman is down, printing carries on.

## Notifications

Open **Settings > Notifications**, press **Add channel**, choose a type, pick the events you want, and save. Use **Test** to send a sample.

The channel types are ntfy, Telegram, Discord, Email (SMTP), Pushover, Bark, CallMeBot (WhatsApp), Home Assistant, Webhook and Apprise. Apprise covers many more services, including Slack, Matrix and Gotify.

Events include:

- print started, finished, failed or paused
- printer faults and suspected print failures
- low filament and reorder warnings
- review requests and queue changes
- failed slices, failed backups, drying runs and smart plug power alerts
- an API key expiring (7 days and 1 day before) or expired; see [API](api.md#expiry)

Each channel can have quiet hours, send a digest on a schedule, or attach a camera photo where the service supports it. You can reword messages under **Message templates**, and check what was sent in the **Delivery log**.

The Home Assistant channel uses the URL and token from the Home Assistant settings above.

To get email about only the prints you start, use **Settings > General > Email notifications**. This needs an email address on your account and [email set up on the server](configuration.md#email).

### Webhooks

A **Webhook** channel sends a JSON `POST` with `event`, `title` and `body`. You can set an `Authorization` header value or your own JSON body template.

If you set a signing secret, each request carries `X-TDMM-Timestamp` and `X-TDMM-Signature`. The signature is `sha256=` followed by the hex HMAC-SHA256 of the timestamp, a dot, and the raw body.

## MQTT relay

The relay publishes printer status to your own MQTT broker, for dashboards and automations. It is separate from the Home Assistant connection.

Open **Settings > Server > MQTT relay** as an admin, turn on **Enable relay**, enter your broker details and save. Topics start with `tdmm` unless you change **Topic prefix**.

| Topic | Contents |
| --- | --- |
| `<prefix>/status` | Whether the relay is online |
| `<prefix>/<serial>/availability` | Whether the printer is online |
| `<prefix>/<serial>/state` | Full printer state as JSON |
| `<prefix>/<serial>/progress` | Progress, layer, time remaining and current job |
| `<prefix>/<serial>/event` | Print events |
| `<prefix>/<serial>/ams/<unit>/<slot>/low_filament` | `true` or `false` |

If you turn on **Accept commands**, publishing `pause`, `resume` or `stop` to `<prefix>/<serial>/command` controls the printer. The answer appears on `<prefix>/<serial>/command_result`. Commands run as the **Service user** you pick.

Anyone who can publish to that topic can stop your print, so protect the broker.

## Smart plugs

You can switch a printer's power, read its energy use, and turn it off after a print.

Open the **Plugs** page and press **Add plug**. Choose a type:

| Type | What you need |
| --- | --- |
| Tasmota | The plug's host, plus user and password if set |
| Home Assistant | A switch entity, and optionally a power sensor. Uses the connection above. |
| MQTT | A command topic. Uses the Home Assistant broker settings, and only sends commands. |
| REST | URLs to turn the plug on and off, and optionally to read its status |

Link the plug to a printer, or leave it standalone. For a linked plug you can power on before a queued print, switch off after a delay or once the nozzle and bed have cooled, and set power alerts or a daily schedule. Automatic switch-off only happens after a print has ended since the plug was turned on.

Turn on **Cuts the printer's own power** only if this plug really feeds the printer.

Adding or editing a plug needs the settings permission. Switching it needs permission to control printers.

## Model site accounts

To import a model, open **Add**, choose **Import from URL** and paste a Thingiverse, Printables or MakerWorld link. **Search galleries** searches all three. Paid models are not imported.

Accounts are set up under **Settings > Accounts**.

| Site | What you need to download |
| --- | --- |
| Thingiverse | An App Token. Create a desktop app at `thingiverse.com/apps/create`, then paste the token into **Gallery site tokens**. |
| Printables | Nothing for free models. |
| MakerWorld | A connected **Bambu Lab account**. Search works without one. |

To follow your saved collections:

- For Printables, fill in **Printables account** with the `auth.refresh_token` cookie from your browser. The card shows where to find it.
- For MakerWorld, install the [browser extension](../extension/README.md). You can also paste the `token` cookie into **MakerWorld web token**, but it expires.

Then choose what to keep synced on the **Collections** page.

MakerWorld models can carry many print profiles. **MakerWorld profiles** lets you import only the ones that fit your printers.

Import only what a model's license and the site's terms allow. These sites can change without notice, so an import may stop working until the app is updated.

## Sidebar links

Add shortcuts to your other tools under **Settings > General > Sidebar links**. Each link opens **Embedded** in the app or in a **New tab**. Many sites refuse to be embedded, so use **New tab** for those.
