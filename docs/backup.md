# Backup and restore

How to save everything the app holds, and how to get it back.

## What to back up

| What | Where it is | Covered by the built-in backup? |
|---|---|---|
| Database | `pgdata` volume | Yes |
| Settings | in the database | Yes, also as `settings.json` |
| Encryption key | `tdmm_data` volume, or `PRINTER_KEY` | **No** |
| Model files | `./library`, or your share or bucket | **No** |
| Print history files, project attachments, thumbnails | `tdmm_data` volume | **No** |
| `.env` | the app's folder | **No** |

The built-in backup saves your database. It does not save your files or your key. Use the [full backup](#make-a-full-backup) as well.

## The encryption key

The app encrypts saved passwords and tokens: printer access codes, storage logins, two-factor secrets, account tokens and so on. The key is a file at `/data/secrets/printer.key` inside the containers.

> **Warning:** A database restored without its key can't read any of those secrets. You would have to enter them all again.

Copy the key somewhere safe, away from your database backups:

```sh
docker compose cp api:/data/secrets/printer.key ./printer.key
```

The file is created the first time the app needs it, so a brand-new install may not have one yet. If you set `PRINTER_KEY` in `.env`, that value is the key, and you only need to keep `.env`.

## Built-in scheduled backups

1. Go to **Settings > Storage**, **Backups**.
2. Turn on **Scheduled backups** and set **Interval (hours)**. The default is 24.
3. Click **Save**, then **Run backup now** to test it.

Each backup is a folder named `backups/<date>-<number>/` with `db.dump` and `settings.json`. It is written to your default storage backend, and the app remembers where, so you can still restore it after you change the default. With local storage, that is `./library/backups/`, on the same disk as everything else. Copy it somewhere else.

The newest 7 are kept. Change that under **Settings > Schedules**, **Scheduled backups**, **Backups to keep**.

### Push backups to a git repository

In the same card, choose a **Git provider**: GitHub, GitLab, Gitea or Forgejo. Then fill in **Repository (owner/name)**, **Branch** and **Access token**, and click **Save**. The token needs permission to write files. For everything but GitHub, also enter the **Base URL**, for example `https://gitlab.com`.

Each backup adds a folder under `tdmm-backups/` with `settings.json` and `db.dump`. A dump over 50 MB is left out, and the backup is then marked **Settings only**. Old folders are never removed.

Use a private repository. The dump contains your whole database, including account details and encrypted secrets. Don't put `printer.key` in it.

## Make a full backup

Run these in the app's folder, while it is running and nothing is uploading or printing.

```sh
mkdir -p ~/tdmm-backup
chmod 700 ~/tdmm-backup
docker compose exec -T db pg_dump -U tdmm -Fc tdmm > ~/tdmm-backup/db.dump
docker compose exec -T api tar -C /data --exclude=./spool -cf - . > ~/tdmm-backup/data.tar
tar -cf ~/tdmm-backup/library.tar library
cp .env ~/tdmm-backup/env
```

`data.tar` includes the key and `env` has your passwords, so keep this folder private. Copy it to another machine or disk.

If your files are on SMB or S3, back them up with your NAS or cloud tools. If you changed `POSTGRES_USER` or `POSTGRES_DB`, use your names instead of `tdmm`.

If you use OrcaSlicer in the browser, its own settings are in the `orcaslicer_config` volume. These commands don't include it.

## Restore

Restore with the same app version as the backup, or a newer one. Never an older one.

### Onto a new machine

1. [Get the files](install.md#install) for that version, but don't start anything.
2. Put your settings and models back.

   ```sh
   cp ~/tdmm-backup/env .env
   tar -xf ~/tdmm-backup/library.tar
   ```

3. Start the database on its own.

   ```sh
   docker compose pull
   docker compose up -d --wait db
   ```

4. Load the database. Replace `tdmm` in `PGPASSWORD=tdmm` with your database password.

   ```sh
   docker compose run --rm --no-deps -T -e PGPASSWORD=tdmm api \
     pg_restore -h db -U tdmm -d tdmm --no-owner < ~/tdmm-backup/db.dump
   ```

   Use this command and not `pg_restore` in the `db` container, which may be too old to read the dump. You may see one ignored error about `transaction_timeout`. It is harmless, but it makes the command exit with status 1, which would stop a script that quits on errors.

5. Put the app data and key back.

   ```sh
   docker compose run --rm --no-deps -T api tar -C /data -xf - < ~/tdmm-backup/data.tar
   ```

6. Start everything.

   ```sh
   docker compose up -d
   ```

Then sign in, check that your models show up, and test the connection to a printer. That proves the key matches.

### If you only have a built-in backup

Follow the same steps with the `db.dump` from the backup folder, and bring your own `.env` and model files. Instead of step 5, put your saved key back:

```sh
docker compose run --rm --no-deps -T api \
  sh -c 'umask 077; mkdir -p /data/secrets; cat > /data/secrets/printer.key' < printer.key
```

Do this before step 6. A built-in backup has no print history files, project attachments or thumbnails. Your models still open and download, and the app makes a missing thumbnail again when you view it.

### Over an existing install

To go back to an older version, first run `git checkout vX.Y.Z`, set `IMAGE_TAG=X.Y.Z` in `.env`, and run `docker compose pull`. Use the version the backup was made with. Otherwise the newer app updates the restored database again.

If model files were deleted or changed since the backup, unpack `library.tar` again too.

The database must be empty before step 4. This deletes the current one:

```sh
docker compose down
docker compose up -d --wait db
docker compose exec db dropdb -U tdmm tdmm
docker compose exec db createdb -U tdmm tdmm
```

Then continue from step 4.

## Restore only your settings

To undo a settings change, go to **Settings > Storage**, **Backups**, and click **Restore settings** on a backup in the list.

This overwrites your app settings with the ones in that backup. It leaves storage backends alone, and it doesn't touch models, printers or users. For those, do a full restore.
