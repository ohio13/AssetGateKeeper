# 05 - Rules reference: every key, in order of precedence

`rules.toml` is the studio's technical contract. This page is the complete
reference: what every key does, what wins when two of them disagree, and where
the sharp edges are.

`templates/rules.toml` is the short starting point; `asset_gatekeeper.example.toml`
is the annotated long form. This page is the reasoning behind both.

**Not sure where to start?** `asset-gatekeeper <folder> --wizard` (on Windows,
double-click `tools\rules_wizard.bat`) asks which engines, art programs,
platforms and kinds of asset the project has - several of each is fine - and
writes one commented `rules.toml` using the keys below: `[naming] preset` for
the engines and tools, the tightest platform as `[mesh]`/`[texture]` with a
`[platforms.<name>]` block per platform, and `[tags.<folder>]` per kind of asset.
See [06 - CLI reference](06-CLI-REFERENCE.md#the-rules-wizard).

## Precedence

Highest wins:

```
1. command line flags        --triangles 900 --textures 512 ...
2. remote rules              --remote-rules URL (a server's published policy)
3. platform profile          [platforms.<name>] selected by platform = "..." or --platform
4. preset                    --preset ps2   (budget numbers only)
5. rules.toml [mesh]/[texture]/[healer]
6. built-in defaults         50,000 tris / 2,048 px / 3 slots
```

Two consequences worth knowing before you debug anything:

* A **preset stores numbers, never a platform name.** If presets stored
  `platform = "n64"`, the project's own `[platforms.n64]` would either override a
  director's edit silently or refuse the file outright when the table was
  missing. Numbers cannot do either.
* A **flag beats everything**, including a platform profile. That is deliberate:
  `--triangles 900` must mean 900, or it is a lie you will chase for an hour.

## [mesh]

| Key | Type | Default | Meaning |
|---|---|---|---|
| `max_triangles` | int | 50000 | hard cap per mesh file |
| `max_material_slots` | int | 3 | distinct materials - a draw-call proxy |
| `check_references` | bool | true | fail on missing `.bin`, `.mtl`, texture paths |
| `allow_outside_references` | bool | false | fail on a reference that resolves outside the watch folder; true downgrades it to a warning (shared texture library) |
| `max_bone_influences` | int | 4 | skin weights per vertex; 4 is the mobile limit |
| `allow_degenerate` | bool | false | true skips the check for flat or collapsed triangles |
| `degenerate` | string | "auto" | what flat or collapsed triangles do: `"auto"` notes a few and fails a mesh where they are more than 1% of it, `"block"` fails on the first, `"warn"` only ever notes them, `"allow"` skips the check. Unreal removes such triangles on import, so a handful changes nothing you can see; many leave cracks |
| `degenerate_ratio` | float | 1e-06 | a triangle is flat when its area is at most this x its longest edge squared; judged by shape, so real-scale small props are not flagged |
| `name_prefixes` | list | [] | optional: mesh names must start with one of these, e.g. `["SM_", "SK_"]` (case-insensitive). The gate checks the file name; Maya, 3ds Max, Blender and Unreal check object names with the same rule |
| `degenerate_epsilon` | float | 0.0 | optional extra: also flag any triangle at or below this area (world units squared); 0 = off |
| `audit_transforms` | bool | false | report non-zero object transforms (review, not failure) |
| `require_indexed` | bool | false | report non-indexed meshes |
| `max_download_mb` | float | 0 (off) | web: the most a browser may fetch to show the model, counting the file and every texture and buffer it names. Khronos' 3D Commerce guidelines ask for 3 MB for one model in view and 500 KB in a banner (the `web` and `web-ad` presets) |
| `nanite` | bool | false | Unreal's Nanite draws these meshes. Usually for one category: `[tags.environment] nanite = true`. A static mesh is then held to `nanite_max_triangles` in place of `max_triangles`; a skinned one keeps the ordinary budget. A glTF that asks for what Nanite cannot draw (see-through materials, morph targets) gets a note. With `targets`, it counts only where Nanite runs (`pc`, `ps5`) |
| `nanite_max_triangles` | int | 1000000 | Nanite draws only the detail a pixel shows, so this budget is about disk space, download and build time |
| `gltf_validator` | bool | false | run Khronos' own validator on every `.gltf` and `.glb`: its errors fail, its warnings are notes. Free and open source: `npm install -g gltf-validator`, or its `gltf_validator` program on the PATH. Without it each file gets a note saying so |
| `size` | [min, max] | none | the model's real-world size: its largest side in metres, 0 for no limit on one side (`[0.3, 2.0]` for a crate). Usually set per category: `[tags.doors] size = [1.8, 3.0]`. A model outside it fails, and a unit mix-up that explains it is named (`100x too big: written in centimetres, read as metres?`) |
| `units` | string | "m" | the unit of OBJ, PLY, STL and OFF files, which carry none: `"m"`, `"cm"`, `"mm"`, `"in"` or `"ft"`. glTF is metres; an FBX, USD, 3MF or Collada file says its own unit |
| `size_check` | string | "warn" | without a `size`, a model whose largest side is under 1 mm or over 10 km gets a note: no real asset is that size. `"off"` turns the note off |

`max_triangles` is per **file**, not per scene. A `.glb` containing six crates is
one asset and gets one budget. If you need per-object budgets, export per object.

## [texture]

| Key | Type | Default | Meaning |
|---|---|---|---|
| `max_edge` | int | 2048 | longest edge in pixels |
| `power_of_two` | bool | true | check for power-of-two sizes: some engines and older machines will not stream or mip others. A note by default (`[severity] power_of_two`) |
| `naming` | bool | true | check for one of `suffixes`. A note by default (`[severity] naming`) |
| `suffixes` | list | `["_Albedo","_Normal","_Roughness","_BaseColor","_ORM"]` | accepted texture suffixes |
| `pbr` | bool | true | base colour must be a brightness real surfaces have. A note by default (`[severity] base_colour`) |
| `pbr_floor` | float | 0.013 | mean light reflected (linear) below this is darker than coal. sRGB 30 of 255 |
| `pbr_ceiling` | float | 0.87 | above this is brighter than fresh snow. sRGB 240 of 255. Until 23 Dec 2026 both limits were read against the stored sRGB values, so a file with its own numbers should check them |
| `pbr_suffixes` | list | `["_Albedo","_Diffuse","_BaseColor"]` | which suffixes are tested for PBR sanity |
| `n64_tmem` | bool | false | each texture must fit the Nintendo 64's 4 KB texture memory in the format its colours allow: 16 colours or fewer load as CI4 (4,096 texels: 64x64, 128x32), 256 or fewer as CI8 (2,048: 64x32), more as RGBA16 (2,048). Textures packed in a `.glb` are held to 4,096 texels. On in the `n64` and `n64-pak` presets. The Expansion Pak adds RAM, not texture memory, so the limit is the same with it. `--preset n64-pak` is the budget for one character shown with little else on screen (a cutscene): 3,000 triangles, 4 materials (body, head, face, eyes), a 128 px edge so a 128x32 strip is allowed, the TMEM rule on |
| `normal_check` | `"warn"`/`"fail"`/`"off"` | `"warn"` | what a normal map's pixels say (files named `_Normal`, `_N`, `_nrm`, `_nor_gl`, `_Normal_DX`...): vectors that are not unit length (saved through an sRGB/gamma conversion), pixels that point into the surface, and which way green points (below) |
| `normal_convention` | `"opengl"`/`"directx"` | from `[naming] preset` | the green your engine reads. Unreal reads DirectX (green down); Unity, Godot, Blender and glTF read OpenGL (green up). Left out, it follows `[naming] preset` when that names one family of engines, and is otherwise unknown (then only a map whose name claims one, like `_nor_gl`, is compared) |
| `mask_check` | `"warn"`/`"fail"`/`"off"` | `"warn"` | what a packed mask's pixels say (`_ORM`, `_ARM`, `_RMA`, `_MRA`, `_MaskMap`): R, G and B the same image (never packed), occlusion nearly black, metallic full of in-between values (another map in its slot), roughness 0 everywhere (smoothness saved as roughness) |

**What the pixels say (17 Nov 2026).** Green direction is read from the pixels
alone: a tangent-space normal map is the slope of a surface, and slopes have no
curl, so the curl measured with green read up and read down tells OpenGL from
DirectX. It is judged in 32-pixel tiles and only tiles with real detail vote: a
flat or noisy map gives no verdict rather than a wrong one, and a map whose parts
disagree (a mirrored half baked the other way) is reported as mixed. Tried on
nine of Khronos' glTF sample normal maps (OpenGL by the glTF spec): six read as
OpenGL and, flipped, as DirectX; two too smooth to judge gave no verdict; one
(DamagedHelmet) reads as DirectX in most of its detailed areas, so check that
kind of result by eye before flipping a map. An animated GIF (or APNG, or animated WebP) gets a note
whatever the settings: engines import its first frame only.

**What the engine will do with it (23 Dec 2026).** Unity and Godot keep a file's
import settings beside it (`Rock_N.png.meta`, `rock_normal.png.import`). Where one is
there, the gate reads it (it never writes it) and says when a good texture will come
out wrong: a normal map imported as an ordinary texture, a roughness or packed map
read as sRGB colour, a colour map read as data, Read/Write left on (a second copy in
memory), no compression, no mip maps. The kind of map comes from the file's name. A
normal map the engine turns over as it imports it (Unity's Flip Green Channel, Godot's
Invert Y) is expected the other way round. The Unreal plug-in asks the same of a
texture's compression and sRGB settings, and gives a mesh with Nanite switched on the
Nanite budget.

**Godot built from the command line (`godot_strict`).** Godot imports every texture
for 2D: uncompressed, no mip maps. The first time the editor *draws* one on a 3D
surface it puts that right by itself (Detect 3D) and rewrites the `.import` file. The
gate allows for this, so such a texture passes. A build made with `--headless` has no
window: nothing is drawn, nothing is put right, whether or not a scene uses the
texture (tried in Godot 4.2.2 and 4.8). A 1024 x 1024 map then takes 3 MB of video
memory instead of 0.7 and shimmers at a distance. For such builds:

```
asset-gatekeeper <project> --once --godot-strict
```

or, for everybody, `[severity] godot_strict = "fail"` (or `"warn"`) in `rules.toml`.
Keep it to the build machine if artists check on import: a new texture is only right
after they have used it once. It looks at surface maps, by name, of 256 pixels and up:

* Detect 3D still on, with no video memory compression or no mip maps;
* a normal map still on *Detect*, which is then compressed like a colour;
* no `.import` file yet, in a Godot project whose **Project Settings > Import Defaults**
  would give a new texture those settings.

To mend one: open the project, look at a scene that uses it, and commit the `.import`
file; or set it in the Import dock. A texture meant to stay as it is (pixel art, 2D):
turn its **Detect 3D** off. That counts as your choice, and is at most a note.

**What the material says (23 Dec 2026).** A model's own materials are read as well
(glTF and GLB, FBX, and an OBJ's `.mtl`), so a texture packed inside the file, or one
whose name says nothing (`image_3.png`), is judged by the slot it is plugged into:
normal map, metal-roughness, occlusion or base colour. Only the channels the material
reads are judged. In a glTF the green of a normal map is OpenGL by the format's own
rule whatever the project's engine, and a mesh whose own tangents turn green over (some
exporters do that to keep a DirectX map) is judged by its tangents. A surface that glows
may be black, and metal may be bright. Findings of one kind are said once per model
("and 5 more base colours"), and the first 96 images of a model are read.

The suffix list is a studio convention, not a universal truth. Change the list
rather than switching `naming` off: a list documents the convention, a boolean
just hides the check.

## [severity]

What each rule does when it finds something: `"fail"` stops the asset, `"warn"`
lets it through with a note, `"off"` does not look (`true` and `false` read as
fail and off). The Rules page shows the same list under **What each rule does**.

```toml
[severity]
naming = "fail"          # a note until your team has agreed on names
triangles = "warn"       # a budget you are still finding
holes = "warn"           # off by default

[tags.hero.severity]     # one category may be stricter or gentler, but not "off"
flipped_faces = "fail"
```

| Rule | Default | What it finds |
|---|---|---|
| `triangles` `material_slots` `bone_influences` `uv_channels` `mesh_memory` | fail | a mesh over its budget |
| `texture_size` `texture_memory` `texel_density` `n64_tmem` | fail | a texture over its budget, or outside the detail range |
| `size` | fail | a model outside its real-world size range |
| `download_size` | fail | a model whose download is over `max_download_mb` |
| `naming` | **warn** | a name outside the convention |
| `power_of_two` | **warn** | a texture size that is not a power of two. The presets for fixed-function machines (`n64` and its like) fail on it |
| `base_colour` | **warn** | a base colour darker than coal or brighter than snow (sRGB 30 to 240) |
| `references` `outside_references` | fail | a missing file; one outside the project |
| `transforms` | fail | scale or rotation left on the object (when `audit_transforms` is on) |
| `lod` `collision` `skeleton` `lightmap` | fail | the rules of those tables |
| `animation` | warn | a clip in which nothing moves, an empty take beside the real one, two clips of one name, keys that are not numbers, a clip named a loop that does not close |
| `animation_limits` | fail | the limits of the `[animation]` table |
| `rig` | warn | two bones of one name, or a bone scaled to nothing |
| `degenerate` | fail | triangles with no area, over 1% of the mesh; fewer are a note (`[mesh] degenerate = "block"` fails on the first) |
| `normal_maps` `packed_masks` `animated_images` | warn | what a texture's pixels say (`normal_check` and `mask_check` say the same) |
| `texture_slots` | warn | an image whose name says one kind of map in a slot of the material that needs another (`Rock_Normal` as base colour) |
| `transparency` | warn | a glTF material set to blend though nothing in it is see-through: it is sorted and overdrawn for nothing |
| `import_settings` | warn | Unity or Godot will import the file wrongly (below); in the Unreal editor, the texture's compression and sRGB settings |
| `godot_strict` | off | Godot import settings that only the open editor puts right, for games built from the command line (above). `--godot-strict` sets it to fail |
| `nanite` | warn | something Nanite cannot draw, on a mesh with `[mesh] nanite` |
| `gltf_validator` | fail | errors from Khronos' glTF validator, with `[mesh] gltf_validator` |
| `broken_vertices` | fail | a corner that is not a number (NaN or infinity) |
| `unweighted` | fail | vertices of a skinned mesh that no bone moves: they stay behind |
| `stray_vertices` | warn | a vertex very far from the rest: the bounds stretch out to it |
| `skin_weights` | warn | glTF bone weights that do not add up to 1 |
| `flipped_faces` | warn | neighbouring faces that point opposite ways, or a closed mesh inside out |
| `normals` | warn | no normals, normals of length zero, or normals pointing into the surface |
| `uvs` | warn | a textured mesh with no UVs, every UV on one point, or UVs more than 64 tiles out |
| `duplicate_faces` | warn | the same face twice, facing the same way: it flickers |
| `loose_vertices` | warn | vertices no face uses (over 1% of the mesh) |
| `split_vertices` | warn | every edge split although nothing differs across it (over half the vertices repeat) |
| `holes` | off | open edges, and edges shared by more than two faces |

A file that cannot be read always fails, whatever the table says. The healer still
fixes names and sizes where they are only notes, when healing is on. Mesh health is
read from FBX, glTF, OBJ, USD and the other mesh formats; what a format cannot carry
(an OBJ has no skin) is not judged. The in-app panels leave mesh health to the gate.

## [naming]

Naming conventions differ between studios and tools, so you can describe yours
instead of adopting ours. Without a `[naming]` table, textures must end in one of
the `[texture] suffixes` (44 common map names by default) and meshes follow
`[mesh] name_prefixes` (off by default).

```toml
[naming]
preset = ["unreal", "substance"]     # ready-made conventions; a name passes if it follows ANY
texture_prefixes = ["TX_"]           # plus your own convention, as one more option
texture_suffixes = ["_Diff", "_Nrm"]
texture_pattern = "^TX_[A-Z][A-Za-z0-9]+_(Diff|Nrm)$"   # a regular expression for the whole name
mesh_prefixes = ["GEO_"]
mesh_pattern = "^GEO_[a-z0-9_]+$"
```

| Preset | Textures | Meshes |
|---|---|---|
| `default` | end in a common map name (`_Albedo`, `_BaseColor`, `_Normal`, `_ORM`, `_MaskMap`, Poly Haven's `_diff` `_nor` `_rough` `_arm`, ... 44 in all) | any name |
| `unreal` | start `T_`, end `_D` `_N` `_R` `_M` `_A` `_O` `_E` `_BC` `_ORM` `_MRA` ... or a common map name | start `SM_` or `SK_` |
| `unity` | end `_Albedo` `_BaseMap` `_BaseColorMap` `_MetallicSmoothness` `_MaskMap` ... or a common map name | any name |
| `gltf` | end `_baseColor` `_metallicRoughness` `_normal` `_occlusion` `_emissive` ... or a common map name | any name |
| `substance` | Substance 3D Painter's export names (`_BaseColor`, `_OcclusionRoughnessMetallic`, ...) | any name |
| `godot` | end `_albedo` `_normal` `_roughness` `_metallic` `_ao` `_orm` ... or a common map name | any name |

The common map names (`_BaseColor`, `_Albedo`, `_Diffuse`, `_Normal`,
`_Roughness`, `_Metallic`, `_AO`, `_Occlusion`, `_Height`, `_Displacement`,
`_Bump`, `_Emissive`, `_Opacity`, `_Mask`, `_Specular`, `_Macro`, `_Detail`,
`_DetailNormal`, `_DetailMask` and Poly Haven's short forms) are accepted by every engine preset: Epic's naming page asks for `T_`
and leaves the map word free, and Unity and Godot name none, so a Substance,
Quixel or TextureGenerator export is right in all of them. In a project whose
one engine is Unity, a `_Roughness` or `_ORM` map passes but carries a note:
Unity's Lit shaders read smoothness, so it needs inverting first.

Matching ignores case and the separators inside a name (`_BaseColor` also
accepts `_base_color`). A normal map may say which way its green points
(`_Normal_DX`, `_nor_gl`, `_N_OpenGL`), and any map may end in an index or a
resolution (`_Albedo_02`, `_diff_4k`). A `[texture] suffixes` or `[mesh] name_prefixes` list in
the same file counts as one more convention. `[texture] naming = false` still
switches texture naming off.

**Let the tool write it.** `asset-gatekeeper <folder> --suggest-naming` reads
the names already in a folder, scores each preset against them, adds the other
map endings and mesh prefixes you use often, and prints a `[naming]` block with
how many of your files it would pass. Paste it into `rules.toml` and edit it.
Nothing is written for you.

## [healer]

| Key | Type | Default | Meaning |
|---|---|---|---|
| `enabled` | bool | false | folder-wide healing; `--auto-heal` turns it on for one run. `--heal <file>` heals one file whatever this says |
| `textures` | bool | true | `.png` and `.tga`: add a missing name suffix (and repoint what names it), make edges a power of two. A texture named `_Normal` (or `_nrm`, `_n`) is renormalised after a resize, so every pixel stays a unit vector |
| `jpg` | bool | false | also heal `.jpg`/`.jpeg`. Off by default: the healed file is re-saved (quality 95, no chroma subsampling), which loses a little detail every time |
| `meshes` | bool | true | `.obj`: delete zero-area faces |
| `texture_mode` | string | `"resize"` | how a non-power-of-two `.png` reaches the next power of two: `resize` resamples it (UVs unchanged); `pad` repeats the edge (every pixel kept, but UVs shift - a UV of 0.5 lands 2.3 % off on 1000 -> 1024) |

Healing never changes resolution, triangle counts or materials: a texture over the
edge budget, or a mesh over its triangles, keeps failing.

Healing is **adopt-only-if-clean**: the repaired file replaces the original only
if it verifies as passing under the same budget. Otherwise the original is
untouched and the failure stands. Every adopted heal keeps the original in
`.agk-backups/`; `asset-gatekeeper <file> --undo-heal` restores it, and
`--heal --dry-run` prints what would happen without writing anything.

## [platforms.<name>]

A project-defined profile: the budgets a *target* can afford. Selected by
`platform = "ps2"` in the file or `--platform ps2` on the command line.

```toml
platform = "ps2"

[platforms.ps2]
max_triangles = 5000
max_material_slots = 3
max_texture_edge = 256
max_bone_influences = 4
max_uv_channels = 1

[platforms.ps2.mesh]
max_mb = 2              # a nested table tightens a threshold

[platforms.ps2.lod]
min_levels = 2
```

Allowed keys: `max_triangles`, `max_material_slots`, `max_texture_edge`,
`max_bone_influences`, `max_uv_channels`, `max_download_mb`, plus nested `[mesh]`/`[texture]`
`[skeleton]` (`max_bones`, `max_bones_per_section`, `max_depth`; see
[\[skeleton\]](#skeleton)), `[lod]` (`min_levels`, `max_ratio`) and
`[collision]` (`max_hulls`, `max_hull_vertices`). `[tags.<name>]` takes the same
nested tables, so a folder of small props can say `[tags.props.lod] min_levels = 1`.
Switches (`[collision] require`, `[lightmap]`, `[skeleton] single_root`) stay
project-wide.

### Several platforms in one run: targets

```toml
targets = ["ps5", "switch2", "quest3"]      # at the top of the file, before any [table]
```

or `--targets ps5,switch2,quest3`, or the boxes on the Rules page. Each name is one
of your own `[platforms.<name>]` tables, or a shipped preset (`--list-presets`).
Every asset is checked once against your rules and once against each platform's
numbers:

```
FAILED: Phones (mid-range): 41,000 triangles exceeds the 15,000 budget (+26,000); also over on Meta Quest 3 / 3S (26,000)   hero.glb  41,000 tris / 2 mat / fits ps5, switch2
```

The tightest platform speaks and the others are listed. For the budgets a platform
sets, its numbers replace `[mesh]` and `[texture]`; a number that a `[tags.*]`
category, an exception or a command-line flag sets for the file still counts as
well. A mesh in a `prop` category gets the platform's prop number. `[severity]`
decides whether being over fails or is a note. Asking for one platform with
`--platform` or `--preset` checks that one only.

Two rules:

* **A profile can only tighten.** There is no key that disables a check, so a
  "low quality" profile cannot become a bypass. `PLATFORM_SECTION_KEYS` enforces
  this at parse time.
* **A profile does not survive a missing table.** `--platform foo` with no
  `[platforms.foo]` is an error with the known names listed - it is never
  silently ignored. (Ignoring it was a real bug in this project; the test that
  caught it is in `tests/test_gatekeeper.py`.)

## Which folders are checked: [filters] and .agkignore

A scan covers the folder you point it at and every folder under it. Three things
narrow that, in the way version control does:

```toml
[filters]
include = ["MM_*"]                      # only files in a folder (or named) MM_..., at any depth
exclude = ["preview_*", "*_src4x.png"]  # never these files, wherever they are
libraries = ["Textures/Library"]        # --audit: unused textures here are not orphans
previews = false                        # true: check TextureGenerator's preview pictures too
```

* **`include`**: patterns relative to the scanned folder. When there are any, a
  file is checked only if it or a folder it sits in matches one. `MM_*` matches
  at any depth; `Art/MM_*/**` is anchored to the scanned folder. Empty (the
  default) means everything. `--include GLOB` on the command line does the same.
* **`.agkignore`**: a file in any folder, in the same syntax as `.gitignore`.
  It covers its own folder and everything below. `#` at the start of a line is a comment (not after a pattern), `!` brings
  something back, a trailing `/` means folders only, a leading `/` anchors to
  the file's folder, `**` matches any depth. A deeper file is read after the
  ones above it and the last matching line wins. An ignored folder is not read
  at all, so a project with thousands of folders stays fast.
* **`exclude`**: file-name patterns, as before.
* **`libraries`**: folders of textures kept for picking (a texture library, a
  TextureGenerator output folder). `--audit` does not call their unused
  textures orphans, and lists them apart. Same pattern syntax as `include`;
  an empty `.agklibrary` file in a folder does the same, and so does
  `--library GLOB` on the command line. Every file in a library is still checked.
* **`previews`**: TextureGenerator writes pictures to look at beside its textures
  (`Preview_Wall_tiling3x3.png`, `Overview_Wall.png`, `Wall_3D_test.jpg`, the test
  models). They are left out by themselves and counted at the end of a scan ("31
  TextureGenerator previews"). A picture with such a name is only taken for one when a
  texture set of the same name is near it, or when it is in a `preview` folder beside a
  set whose `.json` says TextureGenerator made it; the tiling pictures are known by name
  alone. `previews = true` checks them all.

Matching ignores letter case, as Git for Windows does.

Check only the folders that start with your game's initials, inside `MM_Assets`:

```gitignore
# MM_Assets/.agkignore
# every folder here...
/*/
# ...except the MM_ ones
!/MM_*/
# and never a WIP folder, at any depth
WIP/
```

`MM_Assets/MM_Enemies` is checked; `MM_Assets/Enemies` and every `WIP` folder are
not read. Each scan says how many files and folders were left out and why.
A single file checked on its own (a version-control hook, a DCC button) follows
the same `.agkignore` files and `include`, read from the nearest folder above it
that holds `rules.toml` or a repository.

Per-folder **budgets** (a boss gets more triangles than a crate) are categories:
see `[tags.<name>]` below.

## [tags.<name>]

Per-category budgets. A tag is a **folder name or a filename prefix** - never a
pattern.

```toml
[tags.character]
max_triangles = 40000
max_material_slots = 4

[tags.boss]
max_triangles = 120000
max_material_slots = 8
```

### How a path resolves to a tag

```
assets/environments/rock/cliff_01.obj
       ^^^^^^^^^^^^  <- folder tags (nearest ancestor first, 4 levels)
                        ^^^^^^^^  <- filename prefix
```

Order of precedence, most specific first:

1. **filename prefix**: `boss_dragon.obj` -> `boss` if a `[tags.boss]` exists
2. **full filename** (without extension): `cliff_01` -> `cliff 01`
3. **nearest ancestor folder**: `rock` -> `rock`
4. walking up to four levels
5. no tag -> the base `[mesh]`/`[texture]` budget applies

Names are normalised: `environment_rock`, `environment-rock` and
`Environment Rock` are the same tag. Comparison is case-insensitive because
Windows and Perforce both are.

### Typo protection

The gate compares an unknown tag against the known ones and reports near misses:

```
tag 'charcter' is not a known tag; closest match is 'character'
```

* `tag_mode = "suggest"` (default): a **warning**, the asset is still judged by
  whatever budget it resolved to.
* `tag_mode = "strict"`: an **error**, so a misspelled folder cannot slip through
  review with the wrong budget.
* The similarity threshold is 0.75 (difflib ratio). It is not a CLI flag: the
  behaviour must be predictable across every machine, and a per-run threshold
  makes two people disagree about whether a folder is a typo.

This is why tags are folders and not `[tags.*]` glob patterns in the file: a
pattern-based system cannot tell you the folder is misspelled, it just fails to
match and silently applies the default.

## Memory and texel density

Budgets for what an asset costs on the target, not just how big the file is.

```toml
[texture]
max_mb = 4                 # per texture, compressed, with mips (0 = off)
format = "bc7"             # colour textures: bc1 bc3 bc4 bc5 bc6h bc7 astc4x4 astc5x5
normal_format = "bc5"      #   astc6x6 astc8x8 etc2 etc2a rgba8 rgba16f

[mesh]
max_mb = 2                 # per mesh: vertex + index buffers (0 = off)
lightmap_uv = true         # the engine adds a lightmap UV set (Unreal: yes)
depth_index_buffer = true  # and a second index buffer for depth passes (Unreal: yes)
texel_density = [400, 1200]  # pixels per metre of surface
texel_texture = 1024       # texture size assumed when the mesh's material names none

[[totals]]                 # everything under a path, added up (--once runs)
path = "Props/*"
max_mb = 300

[platforms.switch.texture]
max_mb = 2
format = "astc8x8"
```

* **Texture memory** = width x height x bytes per pixel of the format (BC1 0.5,
  BC7 and BC5 1, ASTC 6x6 0.44, RGBA8 4) x 4/3 for mips. A 2048 texture is about
  5.3 MB as BC7 and 2.7 MB as BC1. Textures named `_Normal`, `_nrm` or `_n` use
  `normal_format`. Every texture reports its estimate (`memory_kb` in `--json`
  and telemetry); the budget only applies when `max_mb` is set.
* **Mesh memory** = vertices x vertex size + indices. A vertex is 12 bytes of
  position, 8 of packed tangent frame, 4 per UV set (half floats), 4 for vertex
  colours and 8 for skinning; indices are 16-bit up to 65,535 vertices, else
  32-bit. By default it also counts what Unreal adds to every static mesh on
  import: a generated lightmap UV set (`lightmap_uv`) and a second index buffer
  for depth-only passes (`depth_index_buffer`). Measured on UE 5.3.2 (Nov 2026,
  five meshes from 1,000 to 48,000 triangles): within 7% of Size Map with them,
  37-53% under without. An engine that adds neither (most Unity and Godot
  projects) sets both to `false`. For an FBX the vertex count is what an engine
  builds from it: polygon corners that share a position, normal and UV within
  one material are one vertex, and a UV seam or a hard edge splits it (a
  flat-shaded cube is 24 vertices, not 8).
* **Texel density** = sqrt(UV area x texture pixels / surface area), weighted by
  area over the asset's meshes, in pixels per metre (glTF is in metres; OBJ is
  read as metres; an FBX is placed with its own transforms and converted from
  its unit scale, so a centimetre file and a metre file of the same model agree). A 1 m plane with 0-1 UVs and a 1024 texture is 1024 px/m.
  The texture is the one the material names when it can be read (for an FBX,
  the base-colour map when it sits beside the file), else
  `texel_texture` (and the failure says it assumed one). A mesh without UVs gets
  a note, not a failure.
* **`[[totals]]`** add up the estimate of every asset under `path` (a glob
  relative to the folder holding `rules.toml`, `*` crossing folders). A total
  over budget fails the run - even when every file passes - and is a failing
  case named `[total] <path>` in `--report junit`. Each total's use is printed.
  An asset under the path with no memory estimate (a mesh that could not be read
  or measured; its warning says why) fails the total, naming it, instead of
  counting as 0 MB.
* **At submit time** the Perforce trigger matches `[[exceptions]]` paths against
  the depot path below the folder of the `rules.toml` it used, as a local run
  does: the rules file and the assets are laid out in its temp folder as in the
  depot.
* These are **estimates** in the engine's terms; check a few against the
  engine's own numbers (Unreal: Size Map, `memreport`) before tightening a
  budget on them. `max_texture_mb` and `max_mesh_mb` can be relaxed per asset
  with [[exceptions]].

## [lod]

LOD levels: does the asset ship its lower levels, and does each one actually
save triangles? Off until a key is set.

```toml
[lod]
min_levels = 3      # LOD0 + LOD1 + LOD2 at least (0 = off)
max_ratio = 0.6     # each level at most 60% of the triangles of the one above (0 = off)
```

| Key | Type | Default | Meaning |
|---|---|---|---|
| `min_levels` | int | 0 (off) | the asset must have at least this many levels, **LOD0 included**. An asset with no LODs has 1 level and fails any value above 1, saying so: *no LODs (LOD0 only); at least 3 levels are required: add LOD1-LOD2 (export an LOD group)* |
| `max_ratio` | float | 0 (off) | above 0 and at most 1: every level may keep at most this fraction of the triangles of the level above it. The failure names the level, its ratio and both counts, and the count to get under: *LOD2 of 'Tree' keeps 0.80 of LOD1's triangles (80 of 100); at most 0.6 is allowed: reduce it to 60 triangles or fewer*. A level with no triangles fails too |

Where the levels come from:

| Format | Read as LODs | Who imports them that way |
|---|---|---|
| FBX | an **LOD group** (`LodGroup` node): its children in order are LOD0, LOD1, ... | Unreal ("Import Mesh LODs") and Unity |
| FBX without an LOD group | objects named `<name>_LOD0`, `<name>_LOD1`, ... | Unity builds an LOD group from these; **Unreal does not** (it reads an FBX's LODs only from an LOD group), so the verdict carries a note saying so |
| glTF / GLB | the `MSFT_lod` node extension: the node is LOD0 and its `ids` are LOD1, LOD2, ... (they sit outside the scene) | Babylon.js and other MSFT_lod readers |
| glTF / GLB without MSFT_lod | nodes (or, for an unnamed node, meshes) named `<name>_LOD0`, `<name>_LOD1`, ... | the common export convention; we have not verified an engine that builds LODs from it on glTF import |
| OBJ | nothing: an .obj cannot carry LODs, so `min_levels` above 1 fails it and says to export FBX | - |

Details:

* `_LOD<n>` matching ignores case and DCC namespaces (`props:Rock_LOD1`). A
  plain `<name>` stands in for a missing `<name>_LOD0`. A chain stops at the
  first missing number (`_LOD0`, `_LOD2` is one level), and a lone `_LOD0` is
  a mesh without LODs.
* A level's triangles are those of its node and everything under it, collision
  meshes left out. The `max_triangles` budget is still LOD0's for an FBX LOD
  group and for MSFT_lod (as before); objects that are LODs only by name are
  all counted in it, as before.
* A file with several LOD chains (several meshes, each with its own LOD group)
  is judged by its weakest chain for `min_levels`, and every chain is checked
  for `max_ratio`.
* LODs kept as separate files (`Rock_LOD1.fbx` beside `Rock.fbx`) are not
  joined up: each file is its own asset.
* `--json` and telemetry carry `lod_levels` and `lod0_triangles`,
  `lod1_triangles`, ... (for the chain with the fewest levels); the one-line
  metric says `3 LODs` or `no LODs`. Nothing is added while `[lod]` is off.
* `lod_min_levels` can be waived per asset with [[exceptions]] (`allow = 0`).

## [collision]

Unreal's collision convention: meshes named `UCX_` (convex hull), `UBX_` (box),
`USP_` (sphere) or `UCP_` (capsule) followed by the name of the render mesh
they belong to. Off until the table is there.

Whether the table is there or not, collision meshes are not render geometry: in
an FBX and (since 11 Nov 2026) in a glTF they add nothing to the triangle,
material, UV-set, broken-triangle, memory or texel-density numbers, so the same
asset gets the same verdict in either format.

```toml
[collision]
require = true            # a static mesh must carry collision (default false)
name_must_match = true    # default true once [collision] exists
convex = true             # default true once [collision] exists
max_hulls = 8             # UCX_ hulls per asset (0 = off)
max_hull_vertices = 32    # vertices per UCX_ hull (0 = off)
```

| Key | Type | Default | Meaning |
|---|---|---|---|
| `require` | bool | false | a static mesh must have at least one collision mesh. **Skinned meshes are exempt**: a skeletal mesh uses a physics asset, not UCX_ meshes. The failure gives the name to use: *no collision: a static mesh needs a UCX_ (or UBX_/USP_/UCP_) mesh named after its render mesh, such as UCX_Barrel_00* |
| `name_must_match` | bool | true with a `[collision]` table | every collision mesh must be named after a render mesh, or Unreal ignores it on import and the asset ships without that collision. The failure names the stray mesh and the render meshes it could be named after |
| `convex` | bool | true with a `[collision]` table | every `UCX_` hull must be convex. Unreal does not refuse a concave one: it silently replaces it with its convex hull, filling the dent (a U-shaped hull becomes a block). A flat `UCX_` (a single plane) fails too: there is no volume to build a hull from |
| `max_hulls` | int | 0 (off) | at most this many `UCX_` hulls per asset (boxes, spheres and capsules are cheap and not counted). Each hull is a physics body to test |
| `max_hull_vertices` | int | 0 (off) | at most this many distinct vertices per `UCX_` hull; 0, or 4 and more (a hull needs 4 corners) |

The name rule, as Unreal's FBX importer reads it: `UCX_<RenderMeshName>`, or
`UCX_<RenderMeshName>_<suffix>` where the suffix is anything after a last
underscore, by convention a two-digit number (Unreal's documentation:
`UCX_Tree_01_00` and `UCX_Tree_01_01` both belong to `Tree_01`). Names
compare exactly, **case included**, as Unreal compares them; a DCC namespace is
ignored. The render meshes are the LOD0 meshes, because Unreal imports collision
for LOD0 only: in an FBX LOD group the hull is named after the LOD0 mesh
(Unreal's own export writes `UCX_cube_LOD0` for `cube_LOD0`). In a glTF a hull
may be named after the render node or its mesh.

How convex is tested: for every face of the hull, all of the hull's vertices
must lie on one side of that face's plane (the test does not depend on which
way faces are wound). A vertex further than **1% of the hull's bounding-box
diagonal** on the wrong side makes it concave: a 1.7 cm dent in a 1 m crate.
Smaller deviations, such as a slightly bent quad, change nothing in play and
pass. A hull thinner than 0.01% of its diagonal is flat. The failure gives the
dent as a share of the hull's size and how to fix it (split it into convex
pieces, `UCX_<mesh>_00`, `_01`, ...). Boxes, spheres and capsules (`UBX_`,
`USP_`, `UCP_`) are fitted to their vertices by Unreal and are not tested.

Choosing `max_hull_vertices`: PhysX (Unreal 4) cooks a convex hull of at most
255 vertices, so 255 is the hard ceiling for a UCX_ hull that must survive
import unchanged. Unreal 5's physics (Chaos) has no limit documented; large
hulls are reported to be simplified on import. Unreal's own convex
decomposition tool makes hulls of up to 32 vertices (16 by default), and that
is a good budget for hand-made hulls: 8 for a box, 16 to 32 for a rounded
shape. We have not measured Chaos's behaviour ourselves.

What is read, and what is not:

| Format | Collision read from |
|---|---|
| FBX (binary and ASCII) | objects named `UCX_`/`UBX_`/`USP_`/`UCP_` (as before, they are never part of the triangle budget) |
| glTF / GLB | nodes named so (or, for an unnamed node, meshes). Unreal before 5.4 imports such nodes as ordinary meshes (a bug Epic confirmed and fixed for 5.4); not verified here in an editor |
| OBJ | not checked: with `require` on, an .obj gets a note that its collision was not checked, not a failure |

* Draco-compressed hulls are counted but not tested for convexity (the
  verdict says so); so are hulls made of strips or fans.
* Unreal's other collision sources are not read: simple collision added in the
  Static Mesh editor, "Auto Generate Collision" on import, and `MCDCX_` hulls.
* `--json` and telemetry carry `collision_shapes`, `collision_hulls` and
  `max_hull_vertices`; the metric adds `1 collision`. Nothing is added while
  `[collision]` is absent.
* `collision_require` can be waived per asset with [[exceptions]]
  (`allow = false`).

## [skeleton]

Budgets for the skeleton a skinned mesh uses. Off by default: without a
`[skeleton]` table no skeleton is read. A mesh with no skin is never checked.

```toml
[skeleton]
max_bones = 256              # bones in the skeleton (0 = off)
max_bones_per_section = 75   # bones weighting one material section (0 = off)
single_root = true           # exactly one root bone
max_depth = 0                # longest root-to-tip chain, the root counting 1 (0 = off)

[platforms.mobile.skeleton]  # a target can be stricter
max_bones_per_section = 75
```

| Key | Type | Default | Meaning |
|---|---|---|---|
| `max_bones` | int | 0 (off) | bones in the skeleton(s) the asset's skinned meshes use |
| `max_bones_per_section` | int | 0 (off) | bones with weight on the triangles of one material |
| `single_root` | bool | false | the skeleton must have exactly one root bone |
| `max_depth` | int | 0 (off) | bones in the longest chain from a root to a tip |
| `template` | string | none | the bones a rig must have: `"ue5"` or `"ue4"` (Unreal's mannequins) or `"mixamo"`. A rig that misses one cannot play that skeleton's animations |
| `required_bones` | list | [] | bones of your own that a rig must have, beside the template's. Case, namespaces and Mixamo's `mixamorig:` do not matter |

What counts as a bone:

* **glTF**: the joints (`skins[].joints`) of every skin a mesh node uses. A
  root is a joint whose parent node is not a joint.
* **FBX**: every `LimbNode` joint, and every node a skin cluster binds
  vertices to, connected to the bound ones - up to the root and down through
  unweighted bones (IK targets, twist helpers, tip bones), which are still part
  of the skeleton the engine imports. A plain group above the skeleton (the
  armature object Blender writes, a Maya group) is not a bone, so Blender bones
  without a parent bone are each a root: `skin4.fbx` in the tests has four.

Why each rule exists:

* **`max_bones_per_section`**. A section is one material slot. The engine
  skins a section in one draw call with at most a fixed number of bones; a
  section weighted to more is split into chunks, each an extra draw call.
  Unreal Engine's default limit is 65,536 bones per section (256 without 16-bit
  bone indices), and mobile platforms are capped at **75 bones per section**
  (Epic's [Skeletal Mesh Rendering Paths](https://dev.epicgames.com/documentation/en-us/unreal-engine/skeletal-mesh-rendering-paths-in-unreal-engine)
  page; Project Settings > Engine > Rendering > Skinning). A bone counts for a
  section when its weight on a vertex of that section's triangles is above
  0.0001. Meshes that share a material are one section, as Unreal imports them
  into one skeletal mesh. The failure names the section: give some of its faces
  another material, or weight it to fewer bones.
* **`single_root`**. Unreal's FBX importer refuses a skeleton with more than
  one root ("Multiple roots are found in the bone hierarchy. We only support
  single root bone"). Unreal can also take a plain group node directly above
  the bones as the root bone (it skips Blender's object named `Armature`), so
  such a file may still import; the gate does not guess at that and asks for
  one root bone, which imports everywhere.
* **`max_bones`** and **`max_depth`** are budgets for animation cost (every bone
  is evaluated every frame) and for targets with a hard skeleton limit. A hero
  character can get more with an [[exceptions]] entry (`rule = "max_bones"`).

`--json` and telemetry carry `bones`, `root_bones`, `bone_depth` and
`max_bones_per_section` for a skinned mesh whenever a `[skeleton]` rule is on.
An OBJ has no skin. A meshopt- or Draco-compressed glTF whose weights cannot be
decoded gets a warning that the per-section count was skipped.

## [animation]

The clips of an FBX, glTF or GLB. The result says how many a file holds and how long
they are. Four faults get a note without this table: a clip in which nothing moves (a
T-pose or a single frame is fine), an empty take beside the real one (Mixamo's
`Take 001`), two clips of one name, and a clip with `loop` in its name whose last pose
is more than 5 degrees from its first. The limits below are off until written.

```toml
[animation]
max_seconds = 20
min_seconds = 0.2
fps = 30                       # the rate this project animates at
max_clips = 1                  # one animation a file
name_prefixes = ["A_", "AS_"]

[tags.animations.animation]    # one folder can ask for more
require = true
```

| Key | Type | Default | Meaning |
|---|---|---|---|
| `max_seconds` `min_seconds` | float | 0 (off) | the longest and shortest a clip may be |
| `fps` | float | 0 (off) | keys a second. Keys thinned out to every second or third frame still fit; 24 in a 30 project does not |
| `max_clips` | int | 0 (off) | clips in one file |
| `name_prefixes` | list | [] | how a clip's name must start (`Armature|A_Walk` is read as `A_Walk`) |
| `require` | bool | false | the file must hold a clip that moves something |

A file with clips and no mesh (an animation exported without its character) passes as
**animation only**; it used to fail as an empty export. Clips in a meshopt-compressed
glTF are listed with their length and not judged.

## [lightmap]

An authored lightmap UV set on static (non-skinned) meshes. Off by default:
without a `[lightmap]` table no lightmap UV is read. Not the same as `[mesh]
lightmap_uv`, which only adds the set Unreal *generates* to the memory estimate.
Only LOD0 is asked, in both formats: an FBX LOD group's coarser levels, a glTF's
`MSFT_lod` levels and meshes no node places are left out (the skeleton checks
read LOD0 the same way).

```toml
[lightmap]
require = true               # every static mesh has the set
uv_channel = 1               # which set: 0-7, 1 = the second (Unreal's convention)
inside_unit_square = true    # every lightmap UV within 0-1
max_overlap = 0              # percent of lightmap texels covered twice or more
resolution = 256             # the grid the overlap is measured on
```

| Key | Type | Default | Meaning |
|---|---|---|---|
| `require` | bool | false | a static mesh without UV set `uv_channel` fails |
| `uv_channel` | int | 1 | the lightmap set: FBX's UV layer of that index, glTF `TEXCOORD_<n>` |
| `inside_unit_square` | bool | true once `require` or `max_overlap` is set, else false | every lightmap UV within 0-1 (0.0001 tolerance) |
| `max_overlap` | float | not checked | 0-100: the largest share of covered texels that may be covered more than once; 0 = none |
| `resolution` | int | 256 | 16-4096 texels per side of the overlap grid |

Why: a lightmap stores the baked light of every surface at its own place in
the texture. Two triangles at the same place share one value, so one side's
shadow shows on the other ("bleeding"), and a lightmap does not tile, so a UV
outside 0-1 lands on another surface's texels. Unreal's Generate Lightmap UVs
avoids both, which is why `require` is off unless the studio authors its own.

How the overlap is measured: each lightmap triangle is rasterised into a
`resolution` x `resolution` grid; a texel belongs to a triangle when its centre
is inside it, with the top-left rule GPUs use for a centre exactly on an edge.
So the triangles of one island, and islands that only touch along an edge, never
overlap; mirrored islands count like any other. The figure is texels covered
twice or more, as a percentage of texels covered at all, for the worst mesh of
the asset (each mesh has its own lightmap). A mesh whose lightmap covers no
texel at all (collapsed to a point) fails when `max_overlap` is set. Islands
smaller than a texel are not seen: raise `resolution` to find them. Padding
between islands (bilinear filtering bleeds across one or two texels) is not
checked.

Cost: about two sampled texel centres per covered texel, whatever the
triangle count. A
100,000-triangle glTF checks in about 0.15 s at 256 and 0.4 s at 1024 (one core).
A layout whose triangles each cover the square many times over would need far
more, so above 8.4 million samples the grid is halved until it fits, and a
warning names the grid used. An FBX is parsed once more for these checks.

Formats: FBX (the `LayerElementUV` with that index, `ByPolygonVertex` or
`ByControlPoint`), glTF (`TEXCOORD_<uv_channel>`, also quantised; a
Draco-compressed primitive is skipped with a warning). An OBJ holds one UV set,
so `require` with `uv_channel = 1` fails it and says so; with `uv_channel = 0`
its set is checked like any other. `--json` carries `lightmap_missing`,
`lightmap_uvs_outside`, `lightmap_overlap_texels` and `lightmap_texels`.

## [[exceptions]]

A named, owned, dated waiver: "the boss may use 80,000 triangles until alpha",
without loosening the rule for everyone.

```toml
[[exceptions]]
path = "Characters/Boss/*"      # glob under the folder holding rules.toml; * crosses folders
rule = "max_triangles"          # the setting it relaxes
allow = 80000                   # the value it allows instead
reason = "hero boss, art director sign-off"
owner = "lena"
expires = 2026-12-01            # the last day it applies
```

| Key | Meaning |
|---|---|
| `path` | case-insensitive glob relative to the folder holding `rules.toml` (the watch folder for remote rules); a bare file name (`boss.fbx`) matches that file in any folder |
| `rule` | one of `max_triangles`, `max_texture_edge`, `max_material_slots`, `max_bone_influences`, `max_uv_channels`, `max_bones`, `max_bones_per_section`, `require_power_of_two`, `enforce_texture_naming`, `allow_degenerate`, `check_references`, `pbr_check`, `max_texture_mb`, `max_mesh_mb`, `lod_min_levels`, `collision_require` |
| `allow` | a whole number for the counts (`lod_min_levels = 0` waives the LOD rule), a number of MB for the memory budgets, `true`/`false` for the switches (`collision_require = false`) |
| `reason`, `owner`, `expires` | all required: a waiver nobody owns, with no end date, becomes the real budget |

While it applies, the asset passes with the note *exception: max_triangles =
80,000 for Characters/Boss/\* until 2026-12-01 (lena: ...)*, and in its last 14
days the note says how many are left. The day after `expires` it no longer
applies: if the asset still fails, the failure says the exception expired; if it
now fits the normal budget, nothing is said. At start-up the gate prints how
many exceptions apply, how many expired and how many end within 14 days. An
incomplete or misspelt exception stops the run (exit 2) and names the missing
key. The AssetHealth budget planner publishes exceptions with the project's
budget, so `--remote-rules` clients get them too.

## Full example

```toml
platform = "pc"

[mesh]
max_triangles = 45000
max_material_slots = 3
check_references = true
max_bone_influences = 4
allow_degenerate = false

[texture]
max_edge = 2048
power_of_two = true
naming = true
suffixes = ["_Albedo", "_Normal", "_Roughness", "_AO"]
pbr = true

[healer]
enabled = false
texture_mode = "resize"

[platforms.mobile]
max_triangles = 15000
max_material_slots = 2
max_texture_edge = 1024

[tags.character]
max_triangles = 60000
max_material_slots = 6

[tags.environment]
max_triangles = 30000
max_material_slots = 2

[tags.boss]
max_triangles = 150000
max_material_slots = 8
```

## Where the file is looked for

1. `--rules <path>` if given (missing file is an error);
2. otherwise `rules.toml` next to the folder you are gating.

A rules file that is present but broken is always an error - unknown keys are
refused by name, because a typo in a budget key that silently falls back to a
default is how a project ships 200k-triangle props.

## Checking your rules without running the gate

```
asset-gatekeeper --rules rules.toml --init --yes      # write a commented starter file
asset-gatekeeper <folder> --once --json              # the verdict as JSON
```

There is no --describe flag. To answer "why is this 40k and not 15k", the gate's
startup banner prints the budget it resolved and the source it came from
(`rules <path>` or `rules none (defaults)`), which is the same information.

Next: [06 CLI reference](06-CLI-REFERENCE.md).
