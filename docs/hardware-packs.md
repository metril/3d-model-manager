# Hardware packs, format 1.0

**FIXED** marks what can't change once other people have made packs. Everything else can grow in a 1.x version.

## 1. Three ways in
| You have | You do |
|---|---|
| A spreadsheet or list | Save as CSV (or paste it) and import. No rules: see [an example](../backend/tests/hardware_packs/plain-list.csv). |
| A spreadsheet with files | Zip it with the files; a column `cad` holds the file's name. |
| A pack for others | Add `datapackage.json`. The app's export writes one. |

A plain list is read with the headings, titles and aliases in `kinds.json`: a heading is a field ("Length", "OD"), a common column ("Qty", "Maker"), words to read
("Item", "Size", "Description"), or an extra. Sizes without a name are taken in the order of the kind's fields. What stays open is asked, never guessed ("M5x16": which
head?). A unit in the heading or the cell counts ("Length (in)", "3/4 in"); none = mm. The person sees how each column was read and can correct and save it.

## 2. The pack
A **Data Package v2** (datapackage.org): a zip or folder with `datapackage.json` at its root, or that file alone with the rows in `data`. **FIXED**
- `$schema`: the profile's address. Readers look only at its end, `/hardware-pack/<major>.<minor>/profile.json`, and never fetch it, so the address may move. **FIXED** (the end)
- `name`: which pack this is, in every version. **FIXED** per pack. `version`: x.y.z, required.
- `licenses`, `contributors`, `sources`, `homepage`, `keywords`: as in the standard. The library asks for `licenses`; a private pack needs none.
- Our properties on the standard's objects start with `part:`. **FIXED** Files of our own (`kinds.json`) use no prefix.

`part:role` of a resource: **FIXED** (these three)
- `parts`: a table of parts, `type: "table"` with a Table Schema. At least one.
- `kinds`: definitions of kinds (section 4), as a file or in `data`.
- `file`: optional, more about one file that rows name: `bytes`, `hash`, own `licenses`, `part:pose` `{unit: mm|inch, rotation: [x, y, z, w], seat: [x, y, z]}`:
  a point p is at `rotation * (unit * p) + seat`, seat at 0, z out of the hole. Without a pose the app works it out.
  It may also have its own `sources` (`[{title, path}]`): the first `http` or `https` `path` is shown as where the file came from. A single name in `licenses` is that file's licence (a `title` the name was made from is read instead). Only objects with a text `name`, `title` or `path` are read, here and in the other `licenses` and `sources`. A file the entry already holds (the same bytes) gets the source and licence it lacks, when you may edit it; what it has is never changed.
  The app's export writes both for each file; a licence in words is written as a `name` the standard allows with the words as `title`, and a file with no licence of its own gets `{"name": "unstated"}`, so that the pack's licence is not read as covering it.
- Any other word: kept, not read.

On a table: `part:set` gives values that are the same in every row (`{"kind": "screw"}`); a filled cell wins. On a column:
- `part:field`: which of our fields it fills. Absent: the one with the column's own name, else an extra. `null`: an extra. `text`: words and sizes to read.
- `part:unit`: unit of its numbers, turned into the kind's unit. Known: mm, cm, m, in, ft (1 in = 25.4 mm); any other must be equal to the kind's, else the cell is an extra.
- `part:values`: the supplier's words in ours, `{"BT": "butt"}`.

## 3. Rows
- **Common columns**: `kind, brand, part_number, standard, hole` (mm, hole to model), `notes, url, quantity` (offered as stock), `cad, files`. A kind's own field of the same
  name comes first, so common columns can be added later without breaking a kind. **FIXED** (names and meaning)
- `kind`: an id, or its title, plural or alias, in upper or lower case. **Any other word is fine**: the part becomes a free one of that kind (`custom`), its columns are its fields,
  `size` is `[x, y, z]` or `10 x 5 x 2`. Nobody has to define a kind.
- **Files.** `cad`: one path in the pack, the file that is drawn. `files`: any others (CAD, datasheet, picture), separated by `;`; several columns may point to `files`.
  No `cad`: the first usable CAD file in `files` is drawn. What a file is comes from `mediatype` or its ending. Many rows may name one file. Two files of one row
  with the same last name keep their folder in the name. A missing file is a note; the row is imported. **FIXED**
- `url` is a link to click. An address in `cad` or `files` is never fetched.
- Empty = not known. A value outside a kind's `options` is kept and shown as written.
- **Which row is which.** With a `primaryKey`, the row's address is pack name + resource name + key: a newer version that corrects a size changes that entry's
  suggestion instead of adding a second one. Without one, rows are matched by sameness (4.1) only.

## 4. Kinds are data
`{id, version, title, plural?, aliases?, seat, tone?, fields, interchangeable?, name, standard?, shape?}`; see [the app's own](../backend/app/data/hardware_kinds.json).
- `id`: `namespace:word`, `acme:hinge`. Ids without a namespace belong to the app; a pack can't define them. **FIXED**
- A field has Table Schema's `name, title, type, constraints`, and `unit, aliases, options` (known values with label and aliases), `default` (= same as empty), `identity`,
  `when` (applies only then), `format`. Units and types never change. **FIXED**
- `when`: `{field: value or [values]}`, all must hold. Cases are tried in order, the first that holds is used. The only condition there is. **FIXED**
- `name`, `standard`: a template or cases of templates. `{field}` is the value (its label, if it has one); `[, {field}]` is left out when empty. Names are not identity and may improve. Beside an inch thread a length is written `3/16"` when a whole number of 1/64 in, else `20 mm`.
- `seat`: `into` (body below 0) or `onto` (above 0). **FIXED**: guides store positions by it.
- `format: "thread"` writes a thread one way (`M3x0.5` = `M3`) and gives `thread.system`, `.size` and `.d` (mm). `format: "bearing_code"` likewise for bearing numbers.

### 4.1 Sameness: when are two rows one part? **FIXED, the most important rule**
Same kind, and the same value in every field without `identity: false`. Before comparing: units converted; numbers to 6 decimals; text without upper/lower case and extra spaces;
formats applied; `interchangeable` fields sorted, largest first; empty and `default` values left out (so a kind can get new fields later and old parts stay the same). Numbers inside lists and
objects are written the same way (10.0 = 10). Brand and part number are not identity: two makers' rows of one size are one part with two sources.

### 4.2 Shape recipes
The first case that holds: `{when?, let?, solids}`. `let` is a list of steps in order: `{name: expression}`, or `{table, by, else}`, which gives a size table's columns as names, `else` when
the size is not in it. Solids: `bar` (across, hole?, from, to, sides? 4|6), `box` (size, from), `lathe` (points [r, z], counter-clockwise; sides?, hole?). With `sides`, sizes are across
flats and points up to `hole` stay round. Points that repeat are one.
Expressions: numbers, names, `+ - * / ( )`, `min(a, b)`, `max(a, b)`. **FIXED** (meaning of these; more can be added)
Drawn is, in this order: CAD file, recipe, box of `size`, nothing (listed, not placed).

### 4.3 Changing a kind
`version` counts up. Allowed: new optional fields, options, aliases, cases, better names and shapes. Never: remove or rename a field, change its type, unit, format, default, identity or meaning,
or the seat; make a new field required. For that, make a new kind. Readers keep the installed definition and refuse a newer one that breaks this, naming the difference; parts already there stay.
Same id and version but another definition: the installed one stays, and the person is told.

## 5. What readers must do with things they don't know
| Unknown | Do |
|---|---|
| Property, column, role, resource, file | Keep with the entry or the import, show under "More", write out again on export. |
| `solid`, function or name in a recipe | No recipe: CAD or box. |
| `tone` | Draw as steel. |
| `format`, `type` or `seat` of a field or kind | Don't import those rows; say "needs a newer version of the app". (A guess would give a wrong identity for ever.) |
| Kind without a definition | Free part (`custom`), with the word and all columns kept. |
| `$schema` 1.x, newer | Import, with a note. |
| `$schema` 2.x or higher | Refuse: "needs a newer version of the app". |
| No `$schema` | Any Data Package or bare table: read as a plain list. |

One bad row never stops the others. A newer pack never deletes or overwrites: it adds, fills empty fields, and shows the rest as differences.

## 6. Versions
Profile: a minor version only adds, and every 1.0 pack is valid in every 1.x. Published profile files never change. A pack states the lowest version it needs.

## 7. Security rules for readers
1. Everything in a pack is text to show or numbers to work out. Nothing is run; no `eval`, no template engine, no formulas; the regular expressions a Table Schema may hold (`pattern`) only with an engine
   that runs in linear time (RE2), else ignored with a note.
2. No network: `$schema`, `$ref`, resource paths and links with `http` are never fetched. The library's own address goes through the app's guarded client.
3. Paths: relative, inside the pack, no `..`, no backslash, no leading `/`, no links; one spelling (Unicode NFC, no two that differ only in case). Only files that rows, resources or kinds name are read.
4. Zip: the app's archive guard (real sizes counted while unpacking, not the declared ones). CAD, pictures and documents: the same checks, sandbox and limits as uploads. `hash` and `bytes`, if given, must match.
5. JSON: depth at most 50 levels, no duplicate keys, no NaN or infinity. Descriptor and kinds are read in memory, so at most the app's body limit; tables are read as a stream, any length.
6. Recipes: own parser; an expression at most 200 characters, 1,000 steps and 5,000 points in one recipe, results finite and within 100 m; otherwise no recipe. (Guards against a pack that hangs every guide.)
7. Text is escaped wherever it is shown; `url` and `homepage` only http and https; no HTML from Markdown. CSV export puts `'` before cells that start with `= + - @`, unless they are numbers.
8. A pack can't touch the app's kinds, another pack's kinds, or entries of others: section 4.3, and the app's rights.

## 8. Readers and sources
`detect(file) -> score`, `read(file) -> Package`: CSV, TSV, text, JSON, XLSX and Data Package are readers; each gives the same Data Package object, so check, compare, tick, apply and undo know only that.
The library's index is itself a plain Data Package with one table `packs`: `name, title, version, path, bytes, hash, parts, license`.

## 9. What stays code
The two text formats; unit conversion; the arithmetic and three solids; reading free text ("M3x8 socket head"); colour from material and finish; working out a pose. A pack can't add one of these; a 1.x version can.
