<p align="center"><img src="ui/icon.png" width="96" alt=""></p>

<h1 align="center">Silver Palace Mod Manager</h1>

<p align="center">
  A mod manager for <b>Silver Palace</b>. Pick a character, click Download, start the game.<br>
  No copying files by hand.
</p>

<h3 align="center"><a href="../../releases/latest/download/SilverPalaceModManager.exe">⬇ Download for Windows (.exe)</a></h3>

![Main window](docs/main.png)

## Install

1. [Download `SilverPalaceModManager.exe`](../../releases/latest/download/SilverPalaceModManager.exe).
2. Put it in its own folder, for example `D:\SilverPalaceModManager`. It creates a `data` folder next to itself for your settings and downloaded mods.
3. Double-click it. There is nothing else to install, not even Python.

> **Does Windows say "Windows protected your PC"?** It shows this for programs without a paid digital signature. If you downloaded the file from this page, click **More info → Run anyway**. If you would rather not trust a ready-made file, [run it from source](#run-from-source).

The manager finds the game folder by itself. If the top bar says "Game not found", click that text and choose your Silver Palace folder.

## Add a mod

![Where to click](docs/guide.png)

Close the game before you start.

1. **Pick a character** in the list on the left. Interface, controls and gameplay mods are in the "General" slot.
2. **Click Download** under a mod you like. If it has several files, the manager asks which one you want. To see pictures and a description first, click the preview.
3. **Check the switch.** Green means the mod is on. It turns on by itself after the download.
4. **Click Play.**

The first time you install a mod, Windows may ask for administrator permission. Click **Yes**: if the game is in `Program Files`, mods can't be added there without it. It usually asks only once.

## FAQ

**How do I remove a mod?**
Turn off its green switch. The mod leaves the game but stays in the manager, so you won't have to download it again. To remove it completely, click **⋯ → Delete**.

**How do I go back to the game without mods?**
**⚙ → Turn off all mods**.

**I turned on one skin and another one turned off. Why?**
Each character uses one skin at a time, because skins for the same character conflict. You can change this in **⚙ → One skin per character**.

**The mod is on, but I don't see it in the game.**
- Restart the game. Mods load only at startup.
- Read the mod's description. Some mods need a separate loader or a specific game version.
- Try **⚙ → Where to install .pak mods → ~mods**.

**I already have a mod archive.**
Click **+** at the top and choose the `.zip`, `.7z`, `.rar` or `.pak` file.

**I used to install mods by hand.**
The manager finds them and offers to import them into slots.

**How do updates work?**
The catalog refreshes every 10 minutes, or right away when you click **⟳**. The manager checks your installed mods for new versions each time it starts, and shows an **Update** button next to a mod that has one.

**How do I hide 18+ mods?**
**⚙ → 18+ content → Hide**.

## Please note

Silver Palace has an anti-cheat. Mods, especially `.dll` plugins, may break the game's rules and get your account banned. You use them at your own risk.

The mods in the catalog are made by their authors and downloaded from [GameBanana](https://gamebanana.com/games/24145). This repository contains no mods. This is an unofficial project, not affiliated with the developers of Silver Palace or with GameBanana.

---

## How it works

### Where mods go

| Type | Folder |
|---|---|
| `.pak / .ucas / .utoc` (UE5 IoStore) | `SilverPalace\Mods\SpLocalContent\Content\Paks\WindowsClient\` |
| `.asi / .dll` plugins | `SilverPalace\Binaries\Win64\` |
| XXMI / 3DMigoto | the XXMI Mods folder from the settings |

The manager does not change the game's own files. If the game is in `Program Files`, it creates a `Mods` folder there on the first install and allows writing to it.

### Run from source

You need [Python](https://www.python.org/downloads/) 3.9 or newer.

```
pip install -r requirements.txt
python app.py
```

The window uses WebView2, which Windows 11 usually already has. Without it, the interface opens in your browser. The interface is only available on your own computer, at `127.0.0.1`.

### Build the .exe

```
pip install pyinstaller -r requirements.txt
python tools/build_exe.py
```

GitHub builds the file in [Releases](../../releases) from this code whenever a tag like `v1.3.0` is pushed. See [release.yml](.github/workflows/release.yml).
