# Library

How to get models into your library, find them again and keep them tidy.

## Add models

Open **Add** in the sidebar. You have three choices:

- **Upload files**: name a new model, then add files to it.
- **Import from URL**: paste a model link from Printables, Thingiverse or MakerWorld.
- **Search galleries**: search those sites and import a result.

Some sites need an account or token before search or downloads work. See [model site accounts](integrations.md#model-site-accounts). Where an import came from, and its license when the site gives one, are kept with the model.

To add files to a model you already have, open it and use **Add files**, or drop them on the Files panel. If the same file is already in your library, you are told where. You can still choose **Upload anyway**.

The app recognizes STL, 3MF, sliced `.gcode.3mf` and `.gcode`, OBJ, STEP, IGES, PNG, JPG, WebP, PDF, Markdown, text and Word files. New files are processed in the background to make previews and read print details.

Only the person who started an import, or an admin, can retry or dismiss it if it fails. An import from collection sync counts as started by the person who followed the collection. Imports from the watched folder are for admins.

### Import from a watched folder

Anything you save into `./slicer-watch` next to your compose file can be imported for you. This is handy for slicer exports.

1. Go to **Settings > General** and set **Watched folder poll (seconds)** to a number above 0.
2. Save or copy files into the folder.

Each file is attached to a matching model or gets a new one. Imported files move to `.imported` inside the folder, and files that failed move to `.failed`. Set `WATCH_HOST_DIR` in `.env` to use a different folder.

A file is imported once it has stopped changing. **Watched folder stability delay (seconds)** sets how long that takes.

To get a file you can print, use **File > Export > Export plate sliced file** in your slicer and save the `.gcode.3mf` here.

### Upload every slice from your slicer

A post-processing script can send each slice to your library on its own.

1. In the app, open **Settings > Accounts > Slicer integration**. Create a token and download `slicer_postprocess.py`.
2. In OrcaSlicer or Bambu Studio, open **Process > Others > Post-processing scripts** and add `python3 /path/to/slicer_postprocess.py`.
3. Set two environment variables where your slicer runs: `INTAKE_URL` to `https://models.example.com/api/slicer/intake`, and `INTAKE_TOKEN` to your token.

Each slice is added to your own model of the same name. If you don't have one, a new model is created. For an admin, it can be anyone's model. This sends plain `.gcode`, which is kept in your library but can't be sent to a printer.

### Follow saved collections

**Collections** lets you follow saved lists from MakerWorld, Thingiverse and Printables and sync them with your library. Connect the accounts first, as described in [model site accounts](integrations.md#model-site-accounts). To sync on a schedule, set the interval under **Settings > General**.

## Find models

On the **Models** page, search by name, or use the filters for category, format, tags, favorites, followed collection and **Sliced only**. **Include archived** shows archived models too. You can sort by **Recently updated**, **Recently added**, **Most printed** or **Name**.

Select a model to see its preview pane. Select several to get a bar of bulk actions: add or remove a tag, favorite, **Add to queue**, **Add to project** and **Move to trash**.

Press `?` anywhere to see the keyboard shortcuts.

## Work with a model's files

The **Files** panel can show a list or a grid. Choose **Grouped** to keep the different formats of one part together, along with an image of the same name. Each file's menu has download, rename, move, **Set as cover** and delete.

To put several parts on one bed, see [the plate editor](printing.md#arrange-a-plate).

## View in 3D

Drag to orbit and scroll to zoom. The viewer also has camera presets, solid, wireframe and X-ray shading, a section cut, lighting and background choices, screenshots, and exploding or separating parts. You can step through the plates of a multi-plate file and preview G-code layer by layer.

| Key | Action |
| --- | --- |
| `F` | Fit the view |
| `R` | Auto-rotate |
| `W` | Wireframe |
| `G` | Grid |
| `Shift+F` | Fullscreen |
| `[` `]` | Previous or next plate |
| `0` | All plates |

## Arrange the model page

The panels on a model page are locked by default, so you can't drag them by accident. To move or resize them, open the **Layout** menu and choose **Rearrange panels…**, then press **Done**. **Reset layout** puts everything back.

**Pop out to a window** moves a panel into its own browser window, which is useful with two screens. Allow pop-ups for the site if your browser asks.

## Revisions

A revision is a snapshot of all of a model's files. Before you change a design, create a **New revision** in the **Revisions** panel. Your changes apply to the new one and the old files stay as they were. You can add notes to each revision and compare two of them. The API and AI tools call a revision a version.

The model's owner and admins can delete old revisions, one at a time or all but the current one. They go to the trash, where you can restore them or delete them for good; the trash empties them after the same time as models. The current revision cannot be deleted, nor one with a file that is queued, being sliced or printing. Deleting one for good also removes its notes, assembly and guide. Print history stays.

## Delete, restore and archive

**Move to trash** hides a model. Press **Undo** right away, or restore it later from **Trash**. Trashed models are removed for good after 30 days. You can change that in **Settings > Storage**, where 0 keeps them until you empty the trash yourself.

**Delete permanently** and **Empty trash** remove the files from storage and can't be undone.

Deleted revisions are in the **Trash** too. A revision of a trashed model is listed with its model, not on its own.

To hide a model without deleting anything, use **Archive…**.

Deleting a file inside a model removes it from the current revision only.

## Clean up duplicates

**Duplicates** lists files with identical content and how much space you could get back. In each group, mark the copy to keep, then delete the extras. **Delete all duplicates** does every group at once. Both are permanent, so read the confirmation before you accept it.

## Projects

A project collects what you need to build one thing. Open **Projects**, create one, then add parts from your library. You can also:

- add bought items such as screws, with quantity, cost and a link
- set a due date and see how many parts are printed
- queue the remaining parts, and see what the project has cost
- attach files, export the project, or save it as a template

## Assemblies and exploded views

A revision can hold one assembly: a set of components placed in space, each pointing at a file or at one part of a 3MF or STEP file. It can include exploded views with numbered steps.

You view assemblies on the **Assembly** tab of the viewer, where you can show, hide and isolate parts and step through an exploded view. The web app can't create or edit them. That is done through the [API](api.md) or an [AI tool over MCP](mcp.md).

Lengths are in millimeters with Z up. A new revision copies the assembly. Components whose file has changed or gone are marked **Changed** or **Missing**.

## Assembly guides and parts lists

A revision can hold one assembly guide: printed parts, bought parts, tools and numbered steps that play in 3D on the model itself. Choose **Create guide** on the model page, or let an [AI tool over MCP](mcp.md) write one for you to check. Only the model's owner and admins can edit it. A new revision copies the guide.

- **Follow it:** step through the build and click an instruction to play only that one. Ticks are your own and are saved. You can print the guide or save it as a PDF, with pictures and a QR code back to the app, and download the parts list as CSV.
- **Edit it:** sections and steps on the left, the model in the middle, the step's details on the right. Problems such as a missing file or a count that does not add up are listed under **things to check**. Others can comment on a step.
- **Print progress and cost:** the guide knows which parts you have printed, offers the plates that are left, and adds up the cost. Set **Copies** to build several.
- **Finish build:** starts the count over and, if you like, takes the bought parts from your stock. You can undo it.

## Hardware

**Inventory > Hardware** holds screws, nuts, washers, inserts, standoffs, magnets, bearings and any other bought part. The catalogue is shared; stock belongs to each person.

- **Find or add a part:** type a size, such as `M3x8 socket head`, `608` or `1/4-20 x 1/2 hex`. Standard sizes need no entry first.
- **Makers:** the same size from two makers is one part, so its stock counts together and still shows how much is from whom. Another material is another part. A guide can name the maker it needs.
- **CAD and other files:** add STEP, STL, 3MF, data sheets or pictures to a part, for all makers or one. Guides draw your CAD file, or a simple shape without threads if there is none.
- **Narrow the catalogue:** search, or filter by kind, thread, head or style, length and your stock in the panel on the left (on a phone, the **Filters** button). The minimized panel is one button that counts the filters on. While an import is waiting or running, **Finish import** stands in place of **Import**; its **Back** starts another.
- **Who can change it:** anyone who can edit spools and hardware can add parts. A part is changed or deleted by the person who added it, or an admin, and not while a guide or stock depends on it. To delete several, tick parts or groups (**Select all** ticks all that the search shows), then **Delete**; the parts that cannot go are kept and counted.

## Import and export hardware

Screws, inserts and other parts can be imported into the shared catalogue from a spreadsheet, a list or a [hardware pack](hardware-packs.md), and exported again: **Inventory > Hardware > Import** or **Export**, the [API](api.md), or an [AI tool over MCP](mcp.md).

- **A list:** CSV, TSV, XLSX, JSON or one part per line, such as `M3x8 socket head, 100`. The app shows how it read each column, and you can correct and save that.
- **A pack:** a [Data Package](https://datapackage.org) as described in [the format](hardware-packs.md), with [examples](../backend/tests/hardware_packs). It can bring its own kinds of part, CAD files and licence.
- **Preview first:** every row is marked new, adds to yours, different, there already or refused (with the reason). Nothing is written until you apply.
- **Nothing of yours is overwritten:** an import only adds and fills empty fields. A difference is taken only if you tick it, only on your own entries and never where someone else relies on the part; undo puts it back. Stock is only added if you ask, and only for parts you have none of. Undo takes back the stock the import added (while the amount is unchanged), then removes the parts and makers it added. It keeps those that were changed or added to since, or that stock, a project or a guide uses, and says why.
- **A library of packs:** the standard packs come from [3d-model-manager-hardware](https://github.com/metril/3d-model-manager-hardware). An admin can set another `https` address in the server settings, or empty it to turn the library off. Nothing is downloaded until someone opens the Library tab.
- **Inch parts** show lengths as fractions, such as `#4-40 x 3/16"`; search finds them by the fraction or the millimetres.

## Record the original design

If a file was made from a CAD design, choose **Design source…** in the file's menu. You can note the CAD tool and version, an `https` link, units, key parameters and which parts came from it. The app never opens the design file or fetches the link.

The details follow the file through renames, moves and new revisions. Deleting the file removes them.

## Files changed outside the app

If you move or add files directly on your disk or share, press **Scan library**. The scan:

- finds folders you moved and reconnects them
- adds new folders as draft models for you to review
- reports files that are missing

A scan never deletes files or library entries. It doesn't add anything from recycle bins, hidden folders or system folders. To scan on a schedule, set an interval under **Settings > General**. The first run comes one full interval after you turn it on.

To change where files are stored, see [storage](configuration.md#storage). To protect them, see [backup](backup.md).
