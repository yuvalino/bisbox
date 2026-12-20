<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/yuvalino/bisbox/main/rsc/logo.png" />
  <img alt="bisbox" src="https://raw.githubusercontent.com/yuvalino/bisbox/main/rsc/logo.png" width="96" height="96" />
</picture>

# bisbox

**Python tools for Bohemia Interactive file formats and the addon build pipeline.**

Arma and DayZ. Pure Python, standard library only.

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/yuvalino/bisbox/blob/main/LICENSE)

</div>

bisbox reads and writes the files an addon is made of, and can take a source
folder all the way to a checked, binarised, packed and signed PBO.

## Install

Python 3.10 or newer.

```
pip install bisbox
```

This puts five commands on your path: `makepbo`, `extractpbo`, `rapify`,
`derap` and `pboproject`.

To work on bisbox itself, clone the repo and run `pip install -e .` in it.

## Command-line tools

| Command | What it does |
|---|---|
| `makepbo [options] folder [output]` | Pack a folder into a PBO |
| `extractpbo [options] pbo [destination]` | List or extract a PBO |
| `rapify [options] file [output]` | Text config (`config.cpp`, `.rvmat`, `mission.sqm`) to binarised |
| `derap [options] file [output]` | Binarised config back to text |
| `pboproject [options] folder` | Full build: check, binarise, pack, sign |

Run any of them without arguments for its option list. Options use a
`+X` / `-X` letter style; the newer switches are spelled `--long`.

## Building an addon

`pboproject` runs the whole pipeline on an addon folder that lives on a
project drive (`P:`):

1. scan the sources and lint configs, models and materials
2. copy everything to a temp tree, rapifying configs and materials on the way
3. run Bohemia's `binarize` on editable models and terrains
4. pack the result into a PBO
5. sign it with your private key and copy the public key to `<mod>\keys`

Steps 3 and 5 launch Bohemia's own `binarize` and `dsSignFile`, so DayZ Tools
or Arma 3 Tools must be installed. bisbox finds them through the registry.

A DayZ terrain build:

```
pboproject -P -Engine=dayz +Clean +K=P:\mykey.biprivatekey +M=P:\@MyMod ^
    --stage --no-required-addons "--property=product=dayz ugc" P:\my\terrain
```

Add `--plan` to see what a build would do without creating, changing or
deleting anything.

Extra switches:

| Switch | Effect |
|---|---|
| `--plan`, `--plan=full` | Dry run; `full` lists every file |
| `--stage` | binarize reads a folder of hard links, so the source folder is never modified |
| `--exclude-file=FILE` | Exclude list, one wildcard per line, matched against paths and bare names |
| `--property=NAME=VALUE` | Add a PBO header property |
| `--no-required-addons` | Let binarize read other addons' unbinarised models from the project drive |
| `--strict` / `--tolerant` | Stop, or carry on, when an already-binarised model cannot be read (default: tolerant) |

## Formats

| Format | Read | Write |
|---|---|---|
| PBO (stored and compressed entries, header properties, SHA-1 trailer) | yes | yes |
| Rapified configs (`raP`), with the config preprocessor | yes | yes |
| P3D, editable (MLOD) | yes | yes |
| P3D, binarised (ODOL 40–58, 73, 75, including DayZ 54–56) | yes | no |
| WRP, editable (4WVR, 8WVR, 0WZD, 1WZD) | yes | yes |
| WRP, binarised (OPRW 2–29 and DayZ's 32) | yes | no |
| RTM animations, plain and binarised | yes | yes |
| WSS / WAV sound | yes | yes |
| PAA / PAC textures and `texHeaders.bin` | yes | yes |
| `.bikey`, `.biprivatekey`, `.bisign` | yes | public key from a private key only; signing is left to `dsSignFile` |

Not implemented yet: Visitor project files (`.pew`), encrypted PBOs (`.ebo`),
and writing binarised models or terrains (that is binarize's job).

## Using it from Python

There is one class per format under `bisbox.depbo`, with integer return codes
(0 is success).

```python
from bisbox.depbo.wrp import DeWrp

wrp = DeWrp()
if wrp.wrp_Open(r"P:\my\terrain\world.wrp") == 0:
    print(wrp.wrp_info_str())
    print(wrp.wrp_get_object_count(), "objects")
```

| Module | Class | Format |
|---|---|---|
| `bisbox.depbo.pbo` | `DePbo` | PBO |
| `bisbox.depbo.rap` | `Rapify` | configs |
| `bisbox.depbo.p3d` | `DeP3d` | models |
| `bisbox.depbo.wrp` | `DeWrp` | terrains |
| `bisbox.depbo.rtm` | `DeRtm` | animations |
| `bisbox.depbo.sound` | `BisSound` | sound |
| `bisbox.depbo.tex` | `DeTex` | textures |
| `bisbox.depbo.key` | `DeKey` | keys and signatures |

`bisbox.tools.pboproject.PboProject` is the build pipeline as a class, with
`plan()` for the dry run.

## Tests

```
pip install pytest
pytest
```

The tests build their own small files, so they run anywhere. A few more run
only when real game files are present on `P:` and skip otherwise.
