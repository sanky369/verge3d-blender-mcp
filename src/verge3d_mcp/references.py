"""Built-in Verge3D developer references and MCP prompt templates for agents."""

from __future__ import annotations

V3D_JS_API_REFERENCE = """\
# Verge3D JavaScript API Quick Reference (v3d.js)

Verge3D's `v3d` engine is a Three.js-derived WebGL2/WebXR runtime tailored for Blender/3ds Max/Maya PBR pipelines.

## App Lifecycle (`<app_name>.js`)
```js
const app = new v3d.App('v3d-container', ctxSettings, preloader);
app.loadScene('my_app.gltf', () => {
    app.enableControls();
    app.run();
    runCode(app, PL);
});
```

## Accessing Scene Entities
- Objects: `const obj = app.scene.getObjectByName('Cube');`
- Materials: `const mat = v3d.SceneUtils.getMaterialByName(app, 'Leather');`
- Active Camera: `app.camera` and controls `app.controls` (`OrbitControls` / `FlyingControls` / `FirstPersonControls`)
- Animations: `app.mixer` (`v3d.AnimationMixer`), actions `app.actions` (`AnimationAction[]`)
  ```js
  const action = app.actions.find(a => a.getClip().name === 'Unfold');
  action.reset().setLoop(v3d.LoopOnce, 1);
  action.clampWhenFinished = true;
  action.play();
  ```

## Camera Tweens & Controls
- Smooth orbit tween: `app.controls.tween(targetPos, targetLookAt, durationSec, () => { /* done */ });`
- Enable/disable controls: `app.enableControls()` / `app.disableControls()`
- Rendering on demand / pause: `app.disableRendering()` / `app.enableRendering()`

## Interacting with Puzzles (`ExternalInterface` & `PL.procedures`)
1. Expose JS functions to Puzzles (`call JS function` puzzle):
   ```js
   function prepareExternalInterface(app) {
       app.ExternalInterface.setFinish = function(materialName, hex) {
           const mat = v3d.SceneUtils.getMaterialByName(app, materialName);
           if (mat && mat.color) mat.color.set(hex);
       };
   }
   ```
2. Call Puzzles procedures from JS:
   ```js
   v3d.puzzles.procedures.changeColor('Red');
   ```

## Annotations & Post-Processing
- Add annotation: `app.controls.addAnnotation(obj, 'Label', 'Description', 'elem-id');`
- Outline objects: `app.postprocessing.outlinePass.selectedObjects = [obj];`
- Clipping planes: `app.scene.traverse(...)` or toggle `app.renderer.localClippingEnabled`.

## Compression & Optimization
- LZMA `.xz`: set `initOptions.useCompAssets = true` (or `LOAD_COMP_ASSETS = TRUE` in Init tab) so `app.loadScene` loads `scene.gltf.xz` + `scene.bin.xz`.
- KTX2 textures: include `basis_transcoder.js` + `basis_transcoder.wasm` in app folder and enable `compress_textures` on export (or compress via `verge3d_compress_ktx2`).
"""

BLENDER_V3D_PROPERTIES_REFERENCE = """\
# Verge3D Blender Add-on Properties Reference

## 1. Scene Export Settings (`bpy.data.scenes[0].v3d_export`)
- `copyright` (str): Copyright string written to glTF asset metadata.
- `bake_modifiers` (bool, default True): Apply mesh modifiers (except Armature) before export.
- `bake_armature_actions` (bool, default False): Bake armature actions before export.
- `bake_text` (bool, default False): Export Font objects as meshes.
- `export_constraints` (bool, default True): Export object constraints.
- `export_custom_props` (bool, default False): Export Blender custom properties to glTF extras.
- `export_animations` (bool, default True): Export animations.
- `export_frame_range` (bool, default False): Restrict animation export to scene playback range.
- `export_move_keyframes` (bool, default True): Shift exported keyframes to start at frame 0.
- `lzma_enabled` (bool, default False): Automatically produce `.xz` LZMA-compressed glTF/bin/GLB files.
- `compress_textures` (bool, default False): Compress exported textures to KTX2.
- `optimize_attrs` (bool, default True): Strip unused vertex attributes (e.g. tangents).
- `aa_method` (enum): `AUTO`, `MSAA4`, `MSAA8`, `MSAA16`, `FXAA`, `NONE`.
- `use_hdr` (bool, default False): Enable HDR rendering pipeline.
- `use_oit` (bool, default False): Enable Order-Independent Transparency.
- `eevee_use_shadows` (bool via `scene0.eevee.use_shadows`): Enable/disable shadows globally.
- `shadow_map_type` (enum): `BASIC`, `BILINEAR`, `PCFPOISSON`, `ESM`.
- `shadow_map_side` (enum): `FRONT`, `BACK`, `BOTH`.
- `esm_distance_scale` (float, 0..100, default 1.0): ESM blur scale factor.
- `shadow_cube_size` / `shadow_cascade_size` (enum): `'64'`, `'128'`, `'256'`, `'512'`, `'1024'`, `'2048'`, `'4096'`.
- `ibl_environment_mode` (enum): `PMREM`, `PROBE`, `NONE`.

## 2. Scene Settings (`scene.v3d` & `scene.v3d.outline`)
- GTAO: `use_gtao` (bool), `gtao_distance` (float), `gtao_quality` (0..1), `gtao_factor` (float), `use_gtao_bent_normals` (bool).
- Outline: `enabled` (bool), `edge_strength`, `edge_glow`, `edge_thickness`, `pulse_period`, `visible_edge_color` (RGBA), `hidden_edge_color` (RGBA), `render_hidden_edge` (bool).

## 3. World (`world.v3d`) & Collections (`collection.v3d`)
- `world.v3d.dithering` (bool)
- `collection.v3d.enable_export` (bool)

## 4. Camera (`camera.data.v3d`)
- `controls`: `ORBIT`, `FLYING`, `FIRST_PERSON`, `NONE`
- `enable_pan` (bool), `rotate_speed` (float), `move_speed` (float)
- Orbit limits: `orbit_min_distance`, `orbit_max_distance`, `orbit_min_zoom`, `orbit_max_zoom`, `orbit_min_polar_angle` (rad), `orbit_max_polar_angle` (rad), `orbit_min_azimuth_angle` (rad), `orbit_max_azimuth_angle` (rad), `orbit_target` ([x,y,z]), `orbit_target_object` (Object name), `orbit_target_show` (bool)
- First-Person: `fps_collision_material` (Material name), `fps_gaze_level` (float, default 1.7), `fps_story_height` (float, default 3.0), `enable_pointer_lock` (bool)

## 5. Object (`obj.v3d`) & Line Rendering (`obj.data.v3d.line_rendering_settings`)
- Animation: `anim_auto` (bool), `anim_loop` (`ONCE`, `REPEAT`, `PING_PONG`), `anim_repeat_infinite` (bool), `anim_repeat_count` (float), `anim_offset` (float frames)
- Rendering: `render_order` (int), `frustum_culling` (bool), `use_shadows` (bool), `hidpi_compositing` (bool), `fix_ortho_zoom` (bool)
- Fit to Camera Edge: `canvas_fit_x` (`NONE`, `LEFT`, `RIGHT`, `STRETCH`), `canvas_fit_y` (`NONE`, `TOP`, `BOTTOM`, `STRETCH`), `canvas_fit_shape` (`BOX`, `SPHERE`, `POINT`), `canvas_fit_offset` (float)
- Visibility Breakpoints: `canvas_break_enabled` (bool), `canvas_break_min_width`, `canvas_break_max_width`, `canvas_break_min_height`, `canvas_break_max_height`, `canvas_break_orientation` (`ALL`, `LANDSCAPE`, `PORTRAIT`)
- Line Rendering (Mesh/Curve): `enable` (bool), `color` ([r,g,b]), `width` (float px)

## 6. Material (`mat.v3d`), Image (`img.v3d`), Light (`light.data.v3d.shadow`), LightProbe (`lp.data.v3d`)
- Material: `blend_method` (`AUTO`, `OPAQUE`, `CLIP`, `HASHED`, `BLEND`), `transparency_hack` (`NONE`, `NEAREST_LAYER`, `TWO_PASS`), `render_side` (`FRONT`, `BACK`, `DOUBLE`), `depth_write` (bool), `depth_test` (bool), `dithering` (bool), `gltf_compat` (bool)
- Image: `compression_method` (`AUTO`, `UASTC`, `ETC1S`, `DISABLE`)
- ShaderNodeTexImage: `anisotropy` (`'1'`, `'2'`, `'4'`, `'8'`, `'16'`)
- ShaderNodeTexNoise: `falloff_factor` (0..1), `dispersion_factor` (0..1)
- Light shadow: `radius`, `esm_exponent`, `buffer_clip_start`, `buffer_bias`, `cascade_count` (1..4), `cascade_fade`, `cascade_max_distance`, `cascade_exponent`, `csm_light_margin`
- LightProbe: `use_custom_influence` (bool), `influence_collection` (Collection name), `invert_influence_collection` (bool), `intensity` (float), `falloff` (0..1)
"""

PUZZLES_XML_REFERENCE = """\
# Verge3D Puzzles XML & Custom Plugin Reference

## visual_logic.xml Structure
```xml
<xml xmlns="http://www.w3.org/1999/xhtml">
  <tab name="init" type="InitTab" active="false" scrollx="0" scrolly="0" scale="0.9">
    <block xmlns="https://developers.google.com/blockly/xml" type="initSettings" id="init1" x="0" y="0">
      <field name="LOAD_COMP_ASSETS">FALSE</field>
      <field name="FULLSCREEN">TRUE</field>
      <field name="BKG_TRANSPARENCY">FALSE</field>
      <field name="PRESERVE_DRAW_BUF">FALSE</field>
      <field name="FADE_ANNOTATIONS">TRUE</field>
    </block>
  </tab>
  <tab name="main" type="MainTab" active="true" scrollx="0" scrolly="0" scale="1">
    <!-- Blockly blocks go here -->
  </tab>
</xml>
```

## Saving Puzzles Safely
- Always use `verge3d_puzzles_save` (which posts to App Manager `/storage/xml`).
- App Manager automatically saves a timestamped backup of the previous `visual_logic.xml` into `v3d_app_data/puzzles_backup/`.
- Note: Verge3D apps run `visual_logic.js` at runtime (compiled from `visual_logic.xml` in the browser Puzzles Editor, or directly authored JS when exporting custom logic).

## Custom Puzzles Plugins (`puzzles/plugins/<PluginName>/`)
- `init.plug`: Defines `<category name="My Plugin" color="#3b82f6">...</category>` toolbox blocks and optional `<script>function code() { ... }</script>` preamble.
- `<blockName>.block`: Defines `<template color="..." inline="true" ...>...</template>` and `<script>function template(block){...} function code(block){...}</script>`.
- Use `verge3d_puzzles_plugins(action='read', plugin_name='E-Commerce')` to inspect real Soft8Soft examples!
"""
