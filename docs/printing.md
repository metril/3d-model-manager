# Printing

Connect a Bambu Lab printer, send it prints and keep track of what they used.

The A1 mini is the tested printer. A1, P1, X1, P2S and H2 models are recognized too, but the app labels them **Untested on this model**.

## Before you connect a printer

On an A1 or A1 mini, you need firmware 01.05.00.00 or newer. Older versions don't have Developer Mode.

On the printer's screen:

1. Turn on **LAN-only Mode**, then restart the printer.
2. Turn on **Developer Mode** in the same menu.
3. Note the access code on the LAN-only screen. If it shows zeros, turn LAN-only off and on again.

You also need a working microSD card. Uploads fail without one.

There is a downside. LAN-only Mode disconnects the printer from Bambu Cloud and the Bambu Handy app. Update firmware from the microSD card, or turn the cloud back on for a while. Bambu does not support Developer Mode, so you use it at your own risk. After a firmware update, run **Test connection** again.

The connection to the printer is encrypted, but its certificate is not verified, because Bambu printers sign their own. Keep the printer on a network you trust. Access codes are stored encrypted, so [back up `printer.key`](backup.md#the-encryption-key) along with your data.

## Add a printer

1. Go to **Settings > Printer** and turn on **Enable printer integration**. No restart is needed.
2. Under **Add a printer**, press **Scan** to find it, or type the host yourself.
3. Fill in the name, serial (**Detect** can read it), model and access code.
4. Press **Test connection**, then **Add printer**.

If the test fails, **Run diagnostic** shows which check did not pass. See [troubleshooting](troubleshooting.md).

If you delete a printer later, its print history is kept and shows the printer's name with "(deleted)". Only admins and the person who started a print can see those entries. Prints waiting for it are held until you choose another printer. You can't delete a printer while it is printing.

## Watch and control it

The **Dashboard** shows every printer, and each printer has its own page. Depending on the model you can pause, resume or stop, skip objects, change speed and temperatures, move the axes, load or unload filament, browse the SD card and add maintenance tasks. **Maintenance mode** stops the queue from starting prints on a printer.

Prints you start from a slicer or the touchscreen are detected and recorded too.

### Camera

A1 and P1 series use their built-in camera, and so do X1, P2S and H2 over RTSP. You can also edit a printer and point it at an external camera with an MJPEG, RTSP or snapshot URL.

There is a floating camera, a camera wall for several printers, and **Overlay tokens** that give you a URL for an OBS browser source. Treat that URL like a password.

When a print finishes, its snapshot and timelapse are attached to the history entry. You can trim a timelapse or change its speed. **Layer timelapse** records one frame per layer instead of using the printer's own recording.

## Print something

Open a model and choose **Print** on a file, or **Print…** for the model. The dialog walks you through the file, plate, profile, filament and send steps. Pick the AMS slot or spool for each color, and whether to use bed levelling, flow calibration and timelapse.

A sliced `.gcode.3mf` can go straight to the printer. Other files (3MF, STL, STEP, OBJ) are sliced first with a recipe. A bare `.gcode` file can't be sent.

**Slice…** on its own adds the sliced file to the model, so only the model's owner or an admin sees it. Anyone allowed to print can still print or queue the model, and the app slices it on the way. On someone else's model, **Queue with pipeline…** runs a pipeline that ends in the queue.

The printer must be idle or finished with its last job. If the plate may still have a part on it, you are asked to confirm it is clear before the print starts.

To edit and slice by hand instead, use the [built-in OrcaSlicer](orcaslicer.md).

## Slicing

The slicer service starts with the rest of the app. Turn it off or change its address under **Settings > Server**, where **Test** checks that it answers.

It needs profiles before it can slice. On **Profiles & recipes**, do one of these:

- **Sync Bambu system profiles**, which fetches the presets for your printers (the arrow beside it offers **All Bambu printers**)
- **Import** a profile bundle (`.zip`) from Bambu Studio or OrcaSlicer
- **Cloud presets**, which brings in your own presets from Orca Cloud or Bambu Cloud

For Bambu Cloud, sign in first under **Settings > Accounts**. You can edit any profile in the app, and the change applies to the next slice. Syncing again never overwrites profiles you imported or edited.

The panel on the left (on a phone, the **Filters** button) narrows the lists by profile type, printer, nozzle and layer height. A line under **Nozzle** says where the size comes from, and **Show** > **All** includes what does not fit the printer. Search sits above the list.

A recipe is a saved set of printer, process and filament profiles, so you can slice in one step. Create one on the **Recipes** tab, or use **Save as recipe** in the print dialog. A recipe can send copies to one printer or spread them across idle ones.

A pipeline runs a recipe with extra steps, such as auto-orient, arrange, rename and add to queue. Create it on the **Pipelines** tab and run it from a file's **Slice…** dialog.

## Arrange a plate

Choose **Arrange on plate…** on a file, or select several files first. You can move, rotate and scale parts, **Auto orient** them, **Place on face**, **Auto-arrange**, duplicate, or **Fill plate** with as many copies of one part as fit. **Save** makes a new 3MF, and **Save & Slice** slices it too.

**Combine onto one plate** is the quick version: pick the copy counts and spacing, and the app lays them out.

## Queue

Choose **Add to queue** instead of sending now. The app slices waiting entries and starts them on a matching idle printer. **Queue** in the sidebar shows one lane per printer, plus entries not yet assigned. You can reorder your own entries, but not move them ahead of other people's unless you are an admin or a queue reviewer.

A failed send is tried up to three times. A held entry tells you why.

Under scheduling you can set a start time, require a manual start, require the previous print to succeed, preheat, or power off a [smart plug](integrations.md#smart-plugs) afterwards. **Batches** track a larger quantity of the same part.

By default the queue does not wait for you to empty the plate. Turn on **Require plate clear before the next queued print** under **Settings > Printer**, then press **Mark plate cleared** after removing each print.

### Check the plate with the camera

Plate check compares the camera view with photos of your empty plate and holds a queued print if something is there. Edit a printer, run **Calibrate** with the plate empty, then turn on **Check plate before print**. Use **Test** to tune the threshold.

## AMS and spools

Add your rolls under **Spools**. Each tracks material, color, remaining weight and cost. Filter them by material, location, stock, drying and in use or archived in the panel on the left (on a phone, the **Filters** button). Finished prints subtract what they used. You can print with anyone's spool, but only its owner or an admin can change it.

Assign spools to AMS slots from the printer's page. Spools with a Bambu RFID tag assign themselves. You can also group spools by location, print QR labels, import and export CSV, and see a stock forecast. If you use Spoolman, see [integrations](integrations.md#spoolman).

### Dry filament

On a supported AMS, choose **Dry**, set temperature and time, and start now, at a set time or after the current print. A1 and A1 mini don't support this. P1P and P1S can only start drying from their own screen. Some other models need newer printer firmware.

## History and costs

**History** lists finished, failed and stopped prints, with filament, duration and cost. You can reprint one or download its 3MF. Only the person who started a print, or an admin, can change it, for example to note why it failed or link it to a model. A print started outside the app can be rated and annotated by anyone allowed to print on that printer.

Rate a print **Good** or **Bad**. Bad counts as a failed print. To be asked after each print, turn on **Ask after prints** under **Settings > Printer**.

Set prices under **Settings > General** in **Print cost estimate**: filament per kg, machine time per hour and energy per kWh. Failed and stopped prints are charged for the part that was printed.

Old archived files can be deleted automatically. This is off until you turn on **Archive purge** under **Settings > Storage**. The history entries stay.

**Stats** shows success rate, print activity, time accuracy and filament trends. You can drag and resize the widgets.

### Budgets and approvals

If several people share your printers, an admin can turn on billing under **Finance**. Each person or group then gets a budget, and a queued print that would exceed it is held.

A printer can also require review, so prints from people without review rights wait in the review inbox. See [users and groups](configuration.md#users-and-groups) for permissions.

## Virtual printer

A virtual printer is a fake Bambu printer on your network. Bambu Studio and OrcaSlicer can send to it as if it were real.

1. Go to **Settings > Printer** and press **Add virtual printer**. Only one virtual printer runs at a time: the first one that is enabled.
2. Pick what happens when a slicer sends a print.

| Mode | What happens to the print |
| --- | --- |
| Queue | Added to the print queue |
| Review | Queued, waiting for approval |
| Archive | Stored in the library only |
| Proxy | Queued for a real printer you choose |

3. In your slicer, pick the virtual printer on the **Device** page, or add it by your server's IP and the serial shown.
4. Enter the access code, then print as usual.

The service is part of the normal stack. Allow its [ports](install.md#ports) through your server's firewall.

## Failure detection

The app can watch the camera for spaghetti using a self-hosted Obico model. The `obico-ml` service is already in the stack. It runs on x86-64 only and needs a few gigabytes of memory.

1. Go to **Settings > Server**, turn on **Enable failure detection** and set **ML API URL** to `http://obico-ml:3333`.
2. Press **Test connection**.
3. Edit a printer and turn on **Watch this printer**.
4. Choose what it does on a detection: **Record only**, **Notify** or **Pause the print**.

The printer needs a camera. Don't rely on this as your only safety measure. If you won't use it, `docker compose stop obico-ml` frees the memory.

To get told about finished or failed prints, set up [notifications](integrations.md#notifications).
