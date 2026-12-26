# <img src="docs/images/icon.png" width="64" alt="" align="absmiddle"> Switch Player

A Mac app that builds and plays your own Switch games through [nxnative](https://github.com/seedds/nxnative), without the command line.

**[Download the latest release](https://github.com/DigitalN/SwitchPlayer/releases/latest)** · Apple silicon · macOS 26.6 or later

![The Library: one game building, one not built, one ready to play and one built in NX Play](docs/images/library.png)

## What it does

- Shows your Library as a grid, with each game's own name and eShop artwork.
- Builds a Mac Game app for each game with nxnative, one Build at a time, with progress and Stop, and a Build Log beside your Library to follow a long Build line by line.
- Builds Switch 2 games too, from a `.nup` file or a folder of their files, as nxnative does.
- Plays a built game straight from its artwork, and changes its settings (docked or handheld, language, display mode and more) in a panel of its own.
- Tells you when nxnative has changes for a game you've built, and which ones are worth a rebuild.
- Picks up where NX Play left off: its Library folder, keys file, builds and saves.

Switch Player doesn't include any games or keys.

## Requirements

- An Apple silicon Mac with macOS 26.6 or later.
- For Builds: Xcode with its Metal Toolchain, the .NET SDK, and [Homebrew](https://brew.sh). Get Xcode from the App Store; Build Setup checks for the rest and installs what's missing when you ask.
- Several gigabytes of disk space per game for its build folder.

## Getting started

1. Open the disk image and drag **Switch Player** to **Applications**.
2. Open Switch Player. Coming from NX Play? Your Library folder and keys file are picked up automatically. Otherwise choose **Switch Player → Choose Library Folder…**, with one folder (or one `.nup` file) per game, and **Choose Keys File…** if your games need keys. Switch 2 games, as a `.nup` or a folder of their files, need no keys.
3. **Build Setup** opens when Switch Player starts while something a Build needs is missing, and lists it all (**Build Setup…** in the Switch Player menu shows it any time). Install Xcode first if it's missing, then click **Install in Terminal**: it opens Terminal and installs everything else in order, asking for your Mac's password. Prefer to do it yourself? Each step shows its command with a **Copy** button. Back in Switch Player, once everything has a tick, click **Done**.
4. Click **Build** beside a game. The first Build also downloads nxnative and installs the Python packages it needs, so it takes a little longer.
5. When the game says **Ready**, click its artwork to play.

![Build Setup, with Xcode ready and the commands for the Metal Toolchain, Homebrew, the .NET SDK and the Build tools still to run](docs/images/setup.png)

Closing the window doesn't stop a Build. Quitting Switch Player asks first.

To follow a Build as it goes, open the **Build Log** at the top right of the window: it follows whichever game is building, with a live line for the stage it's on. **Copy Log** copies the whole log, to paste into an issue. A big game's first Build can take hours, most of it translating shaders; a Switch 2 game also needs tens of gigabytes free for its build folder.

## Coming from NX Play

Games NX Play built show **Built in NX Play**. NX Play builds with nxnative's developer mode, which doesn't make a Mac app to open, so Build each game once in Switch Player. That Build reuses the files NX Play already extracted and its shader cache, and brings your NX Play save across.

To bring a save across again later, choose **Import NX Play Save…** from the game's **⋯** menu. Switch Player shows both saves' dates, asks first, and backs up the current save before replacing it.

## Each game's menu

Click **⋯** or right-click a game for **Settings…**, **Build Options…**, **Show Log**, **Show Build Log**, **Show in Finder**, **Rebuild** and **Import NX Play Save…**. Settings… shows the game's settings, the basic ones first: docked or handheld is **Console mode**. **Save** keeps them for the game's next start.

![The ⋯ menu for a game that's ready to play](docs/images/menu.png)

## Staying up to date

**nxnative** changes often. Switch Player compares your built games with the latest nxnative each time it opens and once a day. When a change was made for a game, its tile says *Your version is out of date, consider rebuilding*; other changes say *nxnative has changes since last Build*. Either way the game stays ready to play, with a **Rebuild** button in case you want the changes first. **Switch Player → Check for nxnative Updates…** checks now and tells you what it found. Every Build uses the latest nxnative.

**Switch Player** updates itself from this repository's releases, checking each time it opens and once a day, and shows each step at the bottom of the window. **Switch Player → Check for Updates…** checks now.

### Building with your own nxnative checkout

By default Switch Player keeps its own copy of nxnative and moves it to the latest code at each Build. To build with a checkout of your own instead, for example to try local changes, set `nxnative_checkout` in its settings file; see [Another nxnative checkout](docs/DEVELOPMENT.md#another-nxnative-checkout).

## Development

See [the design](docs/DESIGN.md), [development and release instructions](docs/DEVELOPMENT.md), and [project terminology](GLOSSARY.md).

## License

Switch Player is free software: you can redistribute it and change it under the terms of the [GNU General Public License](LICENSE), version 3 or later. It comes with no warranty. [THIRD-PARTY-NOTICES](THIRD-PARTY-NOTICES) lists the code it adapts and the software the app ships, each under its own license.

The game names and artwork in the screenshots belong to their owners. Switch Player isn't affiliated with or endorsed by Nintendo. Nintendo Switch is a trademark of Nintendo.
