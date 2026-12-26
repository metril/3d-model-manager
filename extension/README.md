# Browser extension

This extension lets you save a MakerWorld, Thingiverse or Printables model to your own 3D Model Manager library while you are looking at it.

It works in Chrome 121 or newer, Firefox 115 or newer, and Safari on macOS. It is not in any extension store, so you install it by hand.

## Install

Download the file for your browser from the [latest release](https://github.com/metril/3d-model-manager/releases/latest). Each zip has a matching `.sha256` file.

### Chrome

1. Download `tdmm-extension-chrome-<version>.zip` and its `.sha256` file into the same folder.
2. Check and unpack it:

   ```sh
   sha256sum -c tdmm-extension-chrome-<version>.zip.sha256
   unzip tdmm-extension-chrome-<version>.zip -d tdmm-extension
   ```

3. Open `chrome://extensions` and turn on **Developer mode**.
4. Press **Load unpacked** and choose the `tdmm-extension` folder. Keep that folder, because Chrome runs the extension from it.

### Firefox

1. Unzip `tdmm-extension-firefox-<version>.zip`.
2. Open `about:debugging#/runtime/this-firefox`.
3. Press **Load Temporary Add-on** and choose `manifest.json` in the unzipped folder.

The extension is unsigned, so Firefox removes it when you restart. Load it again the same way.

### Safari on macOS

The Safari build is an unsigned app that Apple has not notarized.

1. Unzip `tdmm-extension-safari-<version>.zip`.
2. In Terminal, run `xattr -dr com.apple.quarantine "3D Model Manager.app"`, then open the app once.
3. In Safari, open **Settings > Advanced** and turn on **Show features for web developers**.
4. In the **Develop** menu, choose **Allow Unsigned Extensions**. You have to do this again every time Safari restarts.
5. Under **Settings > Extensions**, enable **3D Model Manager** and always allow it on your server and the model sites.

To build it yourself on a Mac, run `extension/safari/build.sh`.

## Connect it to your app

1. In the app, open **Settings > Accounts > Browser extension**, create a token and copy it. It is shown only once.
2. Open the extension's options. In Chrome, right-click its toolbar icon and choose **Options**.
3. Enter your **App address**, such as `https://models.example.com`, and paste the **API token**.
4. Press **Save** and allow access to your app's address when asked.

The options page then shows which account you are using and warns you about missing permissions or a version mismatch.

If you see **Grant access**, press it. Firefox needs this for your app and for the model sites.

Use `https://` unless the app is on your local network. Over plain HTTP your token is not encrypted.

## Save models

- On a model page, click the toolbar icon, choose a collection and tags if you like, and press **Save to my library**.
- Or right-click a link to a model and choose **Save model to my library**.

You can close the popup while the import runs. The toolbar badge shows `…` while it works, `✓` when done and `!` if it failed. Open the popup to see why.

Paid models can't be imported. Some sites also need an account in the app. See [model site accounts](../docs/integrations.md#model-site-accounts).

### Send to a printer

This part is optional.

1. In the app, open **Settings > API** and create a key with the **Manage queue** and **Read status** scopes. You can limit it to certain printers.
2. Paste it into **Printer key** in the extension's options and save.

After an import you can then pick a printer and press **Add to queue**. The right-click menu also gets **Save & queue to printer**.

Only a sliced `.gcode.3mf` file can be queued, and the model must have exactly one. Otherwise the popup sends you to the app.

## MakerWorld collections and sign-in

While you are signed in to MakerWorld, the extension can keep the app up to date. Both options are on by default.

- **Automatically send your MakerWorld cookie to the app.** This keeps followed collections syncing.
- **Sync collections automatically.** When you visit your MakerWorld collections page, your collections and their contents are sent to the app, private ones included.

You can also sync by hand with **Sync collections to app** in the popup. A sync replaces what the app had stored for that list.

Sending the cookie only works if your account in the app can change settings. It also only happens while your browser is running, so visit MakerWorld now and then if syncing stops.

## Update

The extension has the same version number as the app. Update them together.

- **Chrome:** unpack the new zip over the same folder, then press **Reload** on the extension's card.
- **Firefox:** load the new folder as a temporary add-on.
- **Safari:** replace the app and open it once.

## Permissions

| Permission | Why it is needed |
| --- | --- |
| Access to MakerWorld, Thingiverse and Printables | To read the model page you want to save |
| Access to your app's address | To talk to your library. You grant this yourself. |
| `cookies` | To send your MakerWorld sign-in cookie to your app |
| `scripting`, `webNavigation` | To read your MakerWorld collections pages |
| `contextMenus` | For the right-click entries |
| `storage`, `alarms` | To remember settings and follow imports in the background |

The browser may let the extension ask for any web address, but it only asks for the one you enter.

## Running the tests

You need Node 24 or newer. There is nothing to install. From the repository root:

```sh
node --test extension/test/*.test.js
```

Use the glob. Passing only the directory fails on Node 24.

CI also checks the manifest and runs this lint:

```sh
npx web-ext@8 lint --source-dir extension --self-hosted
```

Warnings about the two background keys and Firefox for Android are expected. If `api.js` calls a new endpoint, add it to `test/contract.json`.

To try your changes, load the `extension/` folder with **Load unpacked** and press **Reload** after each edit.
