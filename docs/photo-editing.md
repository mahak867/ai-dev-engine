# Layered photo editing

`apex photo` edits a photo the way Photoshop does: your photo stays the bottom layer and every change
is a layer above it (adjustment layers, masks, fill layers, cut-outs, retouch layers, text). You say
what you want in plain words; APEX turns that into checked steps, builds the layer stack, renders it,
and can write a layered PSD or rebuild the same edit live in Photoshop, GIMP or Krita.

```
apex photo plan   shot.jpg "cut out the subject, put it on a soft gradient, warm it up"
apex photo render shot.jpg "cut out the subject, put it on a soft gradient, warm it up, add a vignette, add the title 'Launch' in white, export PSD"
apex photo render apex-out/shot.apexdoc "add clarity"          # keep editing the saved document
apex photo cutout shot.jpg                                      # the subject on transparency
apex photo psd    shot.jpg "teal and orange, lift the shadows"
apex photo script shot.jpg "cut out the subject, warm it up" --app photoshop [--run]
apex photo apps                                                 # what is installed, what is switched on
```

`render` writes, next to the photo in `apex-out/` (or `--out`), never over anything:

| file | what it is |
|---|---|
| `shot-pro.png` | the result (`--format jpg/webp/tiff`, or say "export jpg") |
| `shot-before-after.png` | before and after side by side |
| `shot-layers.png` | a picture of the layer stack (thumbnails, masks, blend modes, opacity) |
| `shot.apexdoc/` | the editable document: `document.json` plus one PNG per layer and mask |
| `shot.psd` | when asked ("export psd" or `--psd`) |

If a name is taken, APEX uses `shot-pro-2.png` and so on. All of it goes in the undo journal first,
so `apex undo --all` takes it away. Your original is opened read-only and never written.

`apex edit shot.jpg "..."` still works as before. When the simple editor doesn't know the words but
the layered editor does (a background, a cut-out, a vignette, a look, retouching, text), it uses the
layered editor and says "rules (layers)"; otherwise the simple editor answers as it always did.

## From words to steps

Phrases APEX knows are turned into steps by rules, with no model call ("cut out the subject",
"blur the background", "warm it up", "teal and orange", "lift the shadows", "heal the spot at 188,158",
"remove the object at 620,395,760,545", "upscale 2x", "crop to 4:5", ...). Only when a phrase isn't
covered does it ask your configured model, and then only for steps from this menu. Every step, from
rules or a model, is checked against the menu (names, values, ranges) before anything runs; anything
off the menu is refused.

| step | what it makes |
|---|---|
| `cutout` | a "Subject" layer: a copy of your photo with the subject mask |
| `background` | under the subject: gradient / solid / blur / transparent / darken / desaturate |
| `curves`, `levels`, `exposure`, `brightness_contrast` | tone adjustment layers |
| `hue_sat`, `vibrance`, `color_balance`, `photo_filter`, `black_white` | colour adjustment layers |
| `look`, `lut` | a colour look (teal-orange, warm, cool, film-fade, bleach, mono-film) or your own `.cube` |
| `vignette` | a black fill layer with a radial mask |
| `text` | a text layer (placed where it covers the subject least unless you say where) |
| `heal`, `remove_object` | a retouch layer, filled from the surroundings, masked to the area |
| `smooth_skin`, `dodge`, `burn`, `clarity`, `relight`, `blur` | masked adjustment layers |
| `upscale`, `crop`, `resize` | change the whole document |
| `generative_fill`, `ps_action` | Photoshop-only steps (see below) |
| `export` | psd / png / jpg / webp / tiff |

Adjustment steps take `on` (all, subject, background, shadows, midtones, highlights, skin), a
`color_range` ("on the reds"), `opacity` and a `blend` mode, so "warm up only the background" or
"lift the shadows" become masked adjustment layers, as in Photoshop.

## The document

* Layers: pixel, adjustment, fill (solid, linear or radial gradient), text, group, and "app" layers
  (steps only an app can run). Each has visibility, opacity, a blend mode, an optional mask.
* Adjustment layers change everything below them, live: hide one and render again, and it is gone.
* Blend modes follow the W3C Compositing and Blending Level 1 formulas: normal, multiply, screen,
  overlay, darken, lighten, color-dodge, color-burn, hard-light, soft-light, difference, exclusion,
  linear dodge (add), linear burn, and the non-separable hue, saturation, color and luminosity.
  Groups are isolated, or pass-through like Photoshop's default.
* Curves are monotone cubic (Fritsch-Carlson) through Photoshop-style 0..255 points; exposure works
  in linear light; `.cube` 3D LUTs are applied with trilinear interpolation.

## Masks

* Subject: [rembg](https://github.com/danielgatis/rembg) (MIT) with the **birefnet-general** model
  ([BiRefNet](https://github.com/ZhengPeng7/BiRefNet), MIT weights) when rembg is installed, then
  birefnet-portrait, isnet-general-use, u2net. APEX never picks BRIA RMBG by itself: its weights are
  non-commercial without a paid licence. Set `APEX_REMBG_MODEL=bria-rmbg` to choose it, and APEX says so.
* Without rembg: OpenCV GrabCut seeded from the photo's border colours, cleaned up (thin bridges cut,
  holes filled, specks dropped) and edge-refined with a guided filter (He, Sun and Tang). It works
  on clean product shots and simple backdrops; hair and busy scenes need rembg. The layer's note says
  which one made the mask.
* Colour range, skin (YCrCb), luminosity masks (highlights, midtones, shadows), radial and linear
  gradients, rectangles and circles.

## Retouching, and what is classical

* Heal and remove: with `APEX_INPAINT_URL` pointing at an [IOPaint](https://github.com/Sanster/IOPaint)
  server (Apache-2.0; runs [LaMa](https://github.com/advimman/lama), Apache-2.0), APEX sends the
  picture and the mask to `/api/v1/inpaint`. Without it: OpenCV Telea for small spots, and for bigger
  areas a structure-aware row/column fill that carries edges such as a horizon through, with the
  photo's own grain moved in from a plain patch nearby. That is a classical fill: fine on walls,
  skies and tables, weaker on detailed backgrounds. The note says which one ran.
* Skin smoothing: frequency separation inside the skin (or a given) mask.
* Dodge and burn: masked exposure layers. Clarity: local contrast against an edge-aware base, so no halos.
* Upscale: with `APEX_REALESRGAN_BIN` set to
  [realesrgan-ncnn-vulkan](https://github.com/xinntao/Real-ESRGAN-ncnn-vulkan) (MIT;
  [Real-ESRGAN](https://github.com/xinntao/Real-ESRGAN), BSD-3-Clause) it runs the x4plus model.
  Otherwise Lanczos plus edge-aware sharpening, labelled "classical (not AI)".
* Relight: a classical directional light and rim on the subject, labelled as classical.

## PSD

`export psd` writes a layered PSD with [psd-tools](https://github.com/psd-tools/psd-tools) (MIT):
pixel layers, layer masks, blend modes, opacity, groups, visibility. psd-tools cannot write live text
or adjustment layers, so those are **baked** into named pixel layers ("Photo Filter (baked)",
"Text: Launch (baked)") and APEX says which. For live text and real adjustment layers, use the
Photoshop script below.

## Driving the apps

`apex photo script` writes a script that rebuilds the same document in the app, shows you the steps
and the script, and runs it only with `--run` **and** your yes. Each run writes new files
(`shot-photoshop.psd/.png`, an `-assets` folder) and never saves over the original or an earlier run.

* **Photoshop** (Windows, through the COM `DoJavaScript` route in `apex/media/apps.py`): ExtendScript
  that opens your original, then makes the layers natively: Select Subject (or APEX's mask with
  `--apex-masks`) and a mask from the selection, real Curves / Levels / Hue-Saturation / Vibrance /
  Exposure / Brightness-Contrast / Color Balance / Photo Filter / Black & White adjustment layers,
  solid and gradient fill layers, Content-Aware Fill for retouching, live type for text, your actions
  (`run action 'X' from 'Y'`), then `saveAs` copies. Steps Photoshop has no single command for (a
  `.cube` look, clarity, skin smoothing, relight) are placed as named "(APEX render)" layers. The
  script is ES3 (checked with `apps.es3_problems`) and restores your preferences and dialogs.
* **Generative Fill** runs only for an explicit `generative fill 'prompt' at l,t,r,b` and only after
  you say yes to the question that it spends your Adobe generative credits. Without that yes the step
  is left out and the status says so.
* **GIMP 3** (`--app gimp`): a python-fu batch script (`gimp-console -i --batch-interpreter=python-fu-eval`)
  that builds the layers and masks and saves an .xcf and a .png. **GIMP 2.10** (`--app gimp2`): Script-Fu.
  `APEX_GIMP_EXE` points at gimp-console if it isn't found.
* **Krita** (`--app krita`): a Python script; run by `kritarunner` when it is installed, otherwise
  APEX tells you to open it in Tools > Scripts > Scripter.
* **Affinity Photo** has no scripting API: APEX writes the PSD and the steps, and `apex computer`
  (screen control) is the fallback, used only after your yes.

In GIMP, Krita and Affinity, adjustments and text arrive as baked pixel layers (as in the PSD).

## Install

```
pip install "apex[photo-pro]"     # numpy, opencv-python-headless, psd-tools, rembg
```

All of it is optional: without OpenCV the masks and fills fall back to Pillow and numpy, without
psd-tools there is no PSD, without rembg the cut-out uses GrabCut. `apex photo apps` shows what is on.

## Not yet tested on a real Windows machine

The Photoshop script was checked for ES3 safety and run end to end against a mock of Photoshop's
DOM and Action Manager, not in Photoshop itself. The Action Manager descriptors (adjustment layers,
gradient fill, Select Subject, mask from selection, Content-Aware Fill, Generative Fill) follow
Adobe's documented and ScriptListener-recorded forms; Generative Fill from a script is the least
certain. GIMP and Krita scripts were checked for syntax, not run in the apps. The Real-ESRGAN binary
and an IOPaint server were mocked in tests.

## Credits

* W3C, [Compositing and Blending Level 1](https://www.w3.org/TR/compositing-1/): the blend formulas.
* [psd-tools](https://github.com/psd-tools/psd-tools) (MIT): PSD writing and reading.
* [OpenCV](https://opencv.org/) (Apache-2.0): GrabCut, inpainting, morphology.
* [rembg](https://github.com/danielgatis/rembg) (MIT) and [BiRefNet](https://github.com/ZhengPeng7/BiRefNet) (MIT): subject masks.
* [LaMa](https://github.com/advimman/lama) (Apache-2.0) through [IOPaint](https://github.com/Sanster/IOPaint) (Apache-2.0): inpainting.
* [Real-ESRGAN](https://github.com/xinntao/Real-ESRGAN) (BSD-3-Clause) and realesrgan-ncnn-vulkan (MIT): upscaling.
* K. He, J. Sun, X. Tang, "Guided Image Filtering" (ECCV 2010): mask edge refinement and clarity.
* F. N. Fritsch, R. E. Carlson, "Monotone Piecewise Cubic Interpolation" (1980): curves.

Nothing from these projects is copied into APEX; they are optional dependencies or servers you run.
