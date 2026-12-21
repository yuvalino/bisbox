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

Python 3.11 or newer.

```
pip install bisbox
```

This puts eleven commands on your path: `makepbo`, `extractpbo`, `rapify`,
`derap`, `pboproject`, `dep3d`, `dewrp`, `depew`, `convertwrp`, `moveobject`
and `bisbox`.

To work on bisbox itself, clone the repo and run `pip install -e .` in it.

## Command-line tools

| Command | What it does |
|---|---|
| `makepbo [options] folder [output]` | Pack a folder into a PBO |
| `extractpbo [options] pbo [destination]` | List or extract a PBO |
| `rapify [options] file [output]` | Text config (`config.cpp`, `.rvmat`, `mission.sqm`) to binarised |
| `derap [options] file [output]` | Binarised config back to text |
| `pboproject [options] folder` | Full build: check, binarise, pack, sign |
| `dep3d [options] model\|folder` | Inspect a P3D model: LODs, textures, properties; edit and rewrite it |
| `dewrp [options] world\|folder` | Inspect a WRP world: size, objects, land classes; write `layers.cfg` |
| `depew [options] project [text]` | Inspect a Visitor PEW project; export, import and remove objects; make a WRP |
| `convertwrp [options] world [type]` | Convert a WRP to another WRP type or to a PEW project, and a PEW to a WRP |
| `moveobject [options] file\|folder [from to]` | List or rename the file references inside models, worlds, projects and materials |
| `bisbox build [options] [folder]` | `pboproject` on the current folder, with the settings of its `bisbox.toml` |
| `bisbox config show\|path [folder]` | Show the settings a build starts from, and the config files read |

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
| `--config=FILE` | Read this config file in place of the user file and `bisbox.toml` |
| `--no-config` | Read no config file |
| `--warn=NAMES`, `--error=NAMES`, `--ignore=NAMES` | What a check does for this run, see [Warnings](#warnings) |

## Configuration

Build settings can live in TOML files, so a build does not need a long command
line. Sources, each overriding the one before:

1. built-in defaults
2. the user file, `$XDG_CONFIG_HOME/bisbox/config.toml`, or
   `~/.config/bisbox/config.toml` when that variable is not set
3. the project file, `bisbox.toml`, in the addon folder or the nearest folder
   above it
4. the command line

A `bisbox.toml` kept with the addon makes the build the same on every machine:

```toml
[build]
engine = "dayz"
mod = "P:/@MyMod"
key = "P:/mykey.biprivatekey"
sign = true
clean = true
stage = true
required_addons = false
exclude_file = "tools/build_exclude.lst"
properties = { product = "dayz ugc" }
```

With that file in `P:\my\terrain`, the build above is `pboproject -P P:\my\terrain`,
or from inside that folder just:

```
bisbox build
```

From anywhere else, `bisbox -C P:\my\terrain build` does the same: `-C` works as
in git and goes before the command. `bisbox build` takes the same options as
`pboproject` and never pauses. The
folder need not be opened through the project drive: when `P:` is a `subst` of a
real folder and you are in that real folder, the addon is found on `P:` through
its prefix file.
A relative path is taken from the folder the config file is in. An unknown key
or a value of the wrong type stops the build with the file name.

`bisbox config show [folder]` prints every `[build]` key with its value and the
file it came from; `bisbox config path [folder]` prints which files are read.

| Key | Same as | |
|---|---|---|
| `engine` | `+E=` | `"arrowhead"`, `"arma3"` or `"dayz"` |
| `mod` | `+M=` | mod folder the PBO goes to |
| `key`, `sign` | `+K=`, `+K` / `-K` | private key, and whether to sign |
| `clean` | `+C` | clear the temp copy first |
| `pbo_name` | `+L=` | name of the PBO (default: the folder name) |
| `exclude` | `+X=` | list of names never packed |
| `compress`, `exclude_from_compression` | `+Z`, `+Z=` | compression |
| `binarize_configs` | `+B` | rapify `config.cpp` and `mission.sqm` |
| `convert_to_ogg` | `+G` | |
| `png_conversion` | `-H` | DayZ only |
| `island_config` | `+I=` | |
| `automake_pbos` | `+J` | |
| `noisy` | `+N` | |
| `obfuscate` | `+O` | |
| `no_prefix`, `rename_cfgpatches` | `+$`, `+@` | |
| `warnings_are_errors` | `+W` | |
| `exclude_file` | `--exclude-file=` | |
| `stage` | `--stage` | |
| `strict` | `--strict` | |
| `required_addons` | `--required-addons` | `false` is `--no-required-addons` |
| `properties` | `--property=` | table of `name = "value"` |

Also: `temp`, `project_drive`, `shrink_p3d`, `ignore_bis_p3ds`, `strip_binlog`,
`source_folder_is_error`, `skeleton`, `app_id`.

### Warnings

Each check the tools make has a name and one of three states: `"off"` (say
nothing), `"warn"` (say it and carry on) or `"error"` (say it and stop). The
defaults are strict. Change them in the `[warnings]` table of a config file:

```toml
[warnings]
cutscenes = "off"
binarize_errors = "warn"
```

or for one run, with comma separated names:

```
pboproject -P --ignore=cutscenes --warn=binarize_errors P:\my\terrain
rapify -P --warn=cutscenes config.cpp
```

All five tools read the table and take `--warn=`, `--error=`, `--ignore=`,
`--config=` and `--no-config`. This is separate from the tools' own `-W`
option.

`bisbox config show` lists every check with its state. The ones a build most
often meets:

| Name | Default | Reported when |
|---|---|---|
| `cutscenes` | error | a terrain has a `mission.sqm` beside the `.wrp`, or a non-empty `cutscenes[]` |
| `binarize_errors` | error | the binarize log contains the word "error" |
| `binarize_warnings` | warn | the binarize log contains the word "warning" |
| `lod_properties` | warn | a model has odd LOD properties or named selections |
| `town_names` | off | a world has fewer than five named locations |
| `bad_sha` | error | a PBO's checksum does not match |

## Formats

| Format | Read | Write |
|---|---|---|
| PBO (stored and compressed entries, header properties, SHA-1 trailer) | yes | yes |
| Rapified configs (`raP`), with the config preprocessor | yes | yes |
| P3D, editable (MLOD) | yes | yes |
| P3D, binarised (ODOL 40–58, 73, 75, including DayZ 54–56) | yes | rewrite of a model that was read |
| WRP, editable (4WVR, 8WVR, 0WZD, 1WZD) | yes | yes |
| WRP, binarised (OPRW 2–29 and DayZ's 32) | yes | rewrite in its own version, uncompressed |
| Visitor projects (PEW: POSEW 58, 59, 60) | yes | yes |
| RTM animations, plain and binarised | yes | yes |
| WSS / WAV sound | yes | yes |
| PAA / PAC textures and `texHeaders.bin` | yes | yes |
| `.bikey`, `.biprivatekey`, `.bisign` | yes | public key from a private key only; signing is left to `dsSignFile` |

Not implemented yet: encrypted PBOs (`.ebo`), and binarising models or
terrains from their editable form (that is binarize's job).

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
