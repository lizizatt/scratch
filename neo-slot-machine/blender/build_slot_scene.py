"""Procedural Blender 2.90 generator for the Neo Slot Machine 3D scene.

Builds:
  - 3 machined slot-machine cylinders with beveled side rims & 16-face seams
  - Mechanical internals: central drive shaft, pillow-block bearings, and
    toothed encoder/spur gears sitting in the gaps between drums
  - Recessed PCB backplane with raised copper traces, ICs, capacitors, and
    internal LED emitter bars tucked behind the vertical gaps
  - Cabinet bezel housing + perspective camera matching the mockup (30 deg FOV)

Outputs (in neo-slot-machine/blender/):
  - neo_slot_machine.blend   Editable Blender scene
  - render_beauty.png        Full 800x480 render (Cherenkov blue internal LEDs)
  - render_light_mask.png    Static 800x480 light-leak mask (internal white
                             LEDs only, drum faces matte black occluders) for
                             fast additive compositing on ESP32-S3

Usage:
  "C:/Program Files/Blender Foundation/Blender 2.90/blender.exe" -b -P build_slot_scene.py
"""
import math
import os
import bpy
import bmesh

OUT_DIR = os.path.dirname(os.path.abspath(__file__))

REEL_X = [-1.36, 0.0, 1.36]
CYL_RADIUS = 1.45
CYL_WIDTH = 1.14
CYL_RIM_THICK = 0.035
CYL_FACES = 16


def clear_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def make_material(name, base_color, metallic=0.8, roughness=0.35, emission=None, emission_strength=0.0):
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = nt.nodes.get("Principled BSDF")
    bsdf.inputs["Base Color"].default_value = (*base_color, 1.0)
    bsdf.inputs["Metallic"].default_value = metallic
    bsdf.inputs["Roughness"].default_value = roughness
    if emission is not None and "Emission" in bsdf.inputs:
        bsdf.inputs["Emission"].default_value = (*emission, 1.0)
    if "Emission Strength" in bsdf.inputs:
        bsdf.inputs["Emission Strength"].default_value = emission_strength
    return mat


def add_reel_drum(idx, x_center, mat_drum, mat_rim, mat_seam):
    # Main 48-segment cylinder rotated so its axis is along X
    bpy.ops.mesh.primitive_cylinder_add(
        vertices=48,
        radius=CYL_RADIUS,
        depth=CYL_WIDTH,
        location=(x_center, 0.0, 0.0),
        rotation=(0.0, math.pi / 2.0, 0.0),
    )
    drum = bpy.context.active_object
    drum.name = f"ReelDrum_{idx}"
    drum.data.materials.append(mat_drum)
    bpy.ops.object.shade_smooth()

    # Left & right machined metallic side-rim flanges
    for side_name, sx in [("L", -1.0), ("R", 1.0)]:
        rim_x = x_center + sx * (CYL_WIDTH / 2.0 + CYL_RIM_THICK / 2.0)
        bpy.ops.mesh.primitive_cylinder_add(
            vertices=48,
            radius=CYL_RADIUS * 1.015,
            depth=CYL_RIM_THICK,
            location=(rim_x, 0.0, 0.0),
            rotation=(0.0, math.pi / 2.0, 0.0),
        )
        rim = bpy.context.active_object
        rim.name = f"ReelRim_{idx}_{side_name}"
        rim.data.materials.append(mat_rim)
        bpy.ops.object.shade_smooth()

    # 16 raised/grooved face divider ribs around the circumference
    for f in range(CYL_FACES):
        ang = (f / CYL_FACES) * math.pi * 2.0
        ry = -CYL_RADIUS * math.cos(ang)
        rz = CYL_RADIUS * math.sin(ang)
        bpy.ops.mesh.primitive_cube_add(
            size=1.0,
            location=(x_center, ry, rz),
            rotation=(ang, 0.0, 0.0),
        )
        rib = bpy.context.active_object
        rib.name = f"ReelSeam_{idx}_{f}"
        rib.scale = (CYL_WIDTH * 1.002, 0.018, 0.018)
        rib.data.materials.append(mat_seam)

    return drum


def add_spur_gear(name, x_pos, radius=0.65, teeth=18, thickness=0.05, mat=None):
    mesh = bpy.data.meshes.new(name)
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    bm = bmesh.new()
    segs = teeth * 2
    r_inner = radius * 0.86
    r_outer = radius
    verts_front = []
    verts_back = []
    for i in range(segs):
        ang = (i / segs) * math.pi * 2.0
        r = r_outer if (i % 2 == 0) else r_inner
        y = r * math.cos(ang)
        z = r * math.sin(ang)
        verts_front.append(bm.verts.new((-thickness / 2.0, y, z)))
        verts_back.append(bm.verts.new((thickness / 2.0, y, z)))
    bm.faces.new(verts_front)
    bm.faces.new(list(reversed(verts_back)))
    for i in range(segs):
        j = (i + 1) % segs
        bm.faces.new([verts_front[i], verts_front[j], verts_back[j], verts_back[i]])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(mesh)
    bm.free()
    obj.location = (x_pos, 0.0, 0.0)
    if mat:
        obj.data.materials.append(mat)
    return obj


def add_internals(mat_steel, mat_brass, mat_gear):
    # Central drive shaft passing through all 3 drums
    bpy.ops.mesh.primitive_cylinder_add(
        vertices=24,
        radius=0.14,
        depth=4.2,
        location=(0.0, 0.0, 0.0),
        rotation=(0.0, math.pi / 2.0, 0.0),
    )
    shaft = bpy.context.active_object
    shaft.name = "DriveShaft"
    shaft.data.materials.append(mat_steel)
    bpy.ops.object.shade_smooth()

    # Brass bushings & toothed encoder gears in the gaps between drums
    for idx, gx in enumerate([-0.68, 0.68]):
        bpy.ops.mesh.primitive_cylinder_add(
            vertices=24,
            radius=0.22,
            depth=0.09,
            location=(gx, 0.0, 0.0),
            rotation=(0.0, math.pi / 2.0, 0.0),
        )
        bush = bpy.context.active_object
        bush.name = f"Bushing_{idx}"
        bush.data.materials.append(mat_brass)
        add_spur_gear(f"EncoderGear_{idx}", gx - 0.04, radius=0.82, teeth=20, thickness=0.04, mat=mat_gear)
        add_spur_gear(f"DriveGear_{idx}", gx + 0.04, radius=0.58, teeth=14, thickness=0.04, mat=mat_steel)

        # Optical sensor brackets bridging from the backplane toward the encoder gear
        for sz in [-0.68, 0.68]:
            bpy.ops.mesh.primitive_cube_add(size=1.0, location=(gx, 0.72, sz))
            brk = bpy.context.active_object
            brk.name = f"SensorBracket_{idx}_{sz:.2f}"
            brk.scale = (0.12, 0.95, 0.08)
            brk.data.materials.append(mat_gear)

    # Upper & lower cross-tie rods + brass collars bridging across all 3 reels
    for rz in [-1.15, 1.15]:
        bpy.ops.mesh.primitive_cylinder_add(
            vertices=16,
            radius=0.055,
            depth=4.2,
            location=(0.0, 0.65, rz),
            rotation=(0.0, math.pi / 2.0, 0.0),
        )
        rod = bpy.context.active_object
        rod.name = f"CrossRod_{rz:.2f}"
        rod.data.materials.append(mat_steel)
        bpy.ops.object.shade_smooth()
        for idx, gx in enumerate([-0.68, 0.68]):
            bpy.ops.mesh.primitive_cylinder_add(
                vertices=16,
                radius=0.085,
                depth=0.11,
                location=(gx, 0.65, rz),
                rotation=(0.0, math.pi / 2.0, 0.0),
            )
            col = bpy.context.active_object
            col.name = f"RodCollar_{idx}_{rz:.2f}"
            col.data.materials.append(mat_brass)


def add_pcb_backplane(mat_pcb, mat_copper, mat_ic, mat_led):
    y_pcb = 1.68
    # Dark solder-mask PCB board behind the drums
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, y_pcb, 0.0))
    pcb = bpy.context.active_object
    pcb.name = "PCB_Backplane"
    pcb.scale = (4.6, 0.06, 3.3)
    pcb.data.materials.append(mat_pcb)

    # Raised copper traces & IC packages concentrated behind the gaps (X = +-0.68)
    for g_idx, gx in enumerate([-0.68, 0.68]):
        for t_off in [-0.08, -0.03, 0.02, 0.07]:
            bpy.ops.mesh.primitive_cube_add(size=1.0, location=(gx + t_off, y_pcb - 0.04, 0.0))
            tr = bpy.context.active_object
            tr.name = f"PCB_Trace_{g_idx}_{t_off:.2f}"
            tr.scale = (0.018, 0.015, 2.7)
            tr.data.materials.append(mat_copper)

        # IC packages + SMD capacitors
        for ic_z in [-0.55, 0.15, 0.72]:
            bpy.ops.mesh.primitive_cube_add(size=1.0, location=(gx, y_pcb - 0.06, ic_z))
            ic = bpy.context.active_object
            ic.name = f"PCB_IC_{g_idx}_{ic_z:.2f}"
            ic.scale = (0.16, 0.05, 0.24)
            ic.data.materials.append(mat_ic)

        # Internal LED emitter strip tucked behind each vertical gap
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(gx, 1.32, 0.0))
        led = bpy.context.active_object
        led.name = f"InternalLED_{g_idx}"
        led.scale = (0.05, 0.04, 2.5)
        led.data.materials.append(mat_led)

    # Horizontal copper ribbon bus & connectors bridging across the gaps
    for bz in [-0.38, 0.38]:
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, y_pcb - 0.05, bz))
        bus = bpy.context.active_object
        bus.name = f"PCB_Bus_{bz:.2f}"
        bus.scale = (3.4, 0.02, 0.08)
        bus.data.materials.append(mat_copper)
        for gx in [-0.68, 0.68]:
            bpy.ops.mesh.primitive_cube_add(size=1.0, location=(gx, y_pcb - 0.08, bz))
            hdr = bpy.context.active_object
            hdr.name = f"PCB_Header_{gx:.2f}_{bz:.2f}"
            hdr.scale = (0.14, 0.06, 0.14)
            hdr.data.materials.append(mat_ic)


def make_black_holdout_material(name):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    emit = nt.nodes.new("ShaderNodeEmission")
    emit.inputs["Color"].default_value = (0.0, 0.0, 0.0, 1.0)
    emit.inputs["Strength"].default_value = 0.0
    nt.links.new(emit.outputs["Emission"], out.inputs["Surface"])
    return mat


def add_housing_and_camera():
    mat_case = make_black_holdout_material("Cabinet_PureBlack")
    # Top, bottom, left, right cabinet walls framing the 3 drums in pure black
    walls = [
        ("Wall_Top", (0.0, 0.2, 1.72), (5.6, 3.2, 0.25)),
        ("Wall_Bot", (0.0, 0.2, -1.72), (5.6, 3.2, 0.25)),
        ("Wall_Left", (-2.24, 0.2, 0.0), (0.65, 3.2, 3.6)),
        ("Wall_Right", (2.24, 0.2, 0.0), (0.65, 3.2, 3.6)),
    ]
    for name, loc, sc in walls:
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=loc)
        w = bpy.context.active_object
        w.name = name
        w.scale = sc
        w.data.materials.append(mat_case)

    # Camera matching mockup FOV (30 deg vertical)
    cam_data = bpy.data.cameras.new("MainCamera")
    cam_data.lens_unit = "FOV"
    cam_data.angle_y = math.radians(30.0)
    cam_data.sensor_fit = "VERTICAL"
    cam = bpy.data.objects.new("MainCamera", cam_data)
    bpy.context.collection.objects.link(cam)
    cam.location = (0.0, -6.1, 0.0)
    cam.rotation_euler = (math.pi / 2.0, 0.0, 0.0)
    bpy.context.scene.camera = cam


def add_lights():
    # Soft front-top-left key light (turned off during light-mask pass)
    key_data = bpy.data.lights.new("FrontKeyLight", type="AREA")
    key_data.energy = 140.0
    key_data.size = 2.5
    key_data.color = (0.85, 0.93, 1.0)
    key = bpy.data.objects.new("FrontKeyLight", key_data)
    bpy.context.collection.objects.link(key)
    key.location = (-1.4, -4.8, 2.2)
    key.rotation_euler = (math.radians(65.0), 0.0, math.radians(-16.0))

    # Internal Cherenkov-blue cabinet area lights behind the gaps
    inner_lights = []
    for idx, lx in enumerate([-0.68, 0.68]):
        ld = bpy.data.lights.new(f"InnerLight_{idx}", type="AREA")
        ld.shape = "RECTANGLE"
        ld.size = 0.24
        ld.size_y = 2.6
        ld.energy = 180.0
        ld.color = (0.14, 0.62, 1.0)
        lo = bpy.data.objects.new(f"InnerLight_{idx}", ld)
        bpy.context.collection.objects.link(lo)
        lo.location = (lx, 1.15, 0.0)
        lo.rotation_euler = (math.radians(-90.0), 0.0, 0.0)
        inner_lights.append(lo)

    return key, inner_lights


def configure_render(width=800, height=480):
    scene = bpy.context.scene
    scene.render.engine = "BLENDER_EEVEE"
    scene.eevee.use_bloom = True
    scene.eevee.bloom_threshold = 0.35
    scene.eevee.bloom_intensity = 0.45
    scene.eevee.bloom_radius = 6.5
    scene.eevee.taa_render_samples = 32
    scene.render.resolution_x = width
    scene.render.resolution_y = height
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"

    world = bpy.data.worlds.new("CabinetWorld")
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    bg.inputs["Color"].default_value = (0.0, 0.0, 0.0, 1.0)
    bg.inputs["Strength"].default_value = 0.0
    scene.world = world


def main():
    clear_scene()
    configure_render(800, 480)

    mat_drum = make_material("Drum_Gunmetal", (0.11, 0.15, 0.20), metallic=0.88, roughness=0.32)
    mat_rim = make_material("Drum_SideRim", (0.26, 0.31, 0.38), metallic=0.95, roughness=0.22)
    mat_seam = make_material("Drum_Seam", (0.04, 0.05, 0.07), metallic=0.6, roughness=0.5)
    mat_steel = make_material("Machined_Steel", (0.35, 0.40, 0.46), metallic=0.95, roughness=0.25)
    mat_brass = make_material("Brass_Bushing", (0.72, 0.52, 0.18), metallic=0.95, roughness=0.28)
    mat_gear = make_material("Dark_Gear", (0.18, 0.22, 0.28), metallic=0.9, roughness=0.32)
    mat_pcb = make_material("PCB_SolderMask", (0.02, 0.05, 0.07), metallic=0.1, roughness=0.45)
    mat_copper = make_material("PCB_Copper", (0.68, 0.42, 0.18), metallic=0.9, roughness=0.25)
    mat_ic = make_material("PCB_IC", (0.03, 0.03, 0.04), metallic=0.05, roughness=0.55)
    mat_led = make_material("Internal_LED", (0.14, 0.62, 1.0), metallic=0.0, roughness=0.2, emission=(0.14, 0.62, 1.0), emission_strength=6.0)

    for idx, x in enumerate(REEL_X):
        add_reel_drum(idx, x, mat_drum, mat_rim, mat_seam)

    add_internals(mat_steel, mat_brass, mat_gear)
    add_pcb_backplane(mat_pcb, mat_copper, mat_ic, mat_led)
    add_housing_and_camera()
    key_light, inner_lights = add_lights()

    # Save editable .blend file
    blend_path = os.path.join(OUT_DIR, "neo_slot_machine.blend")
    bpy.ops.wm.save_as_mainfile(filepath=blend_path)

    # Pass 1: Beauty render (800x480)
    beauty_path = os.path.join(OUT_DIR, "render_beauty.png")
    bpy.context.scene.render.filepath = beauty_path
    bpy.ops.render.render(write_still=True)

    # Pass 2: Static internal light-leak mask (800x480; front key off, drum faces matte black)
    key_light.hide_render = True
    for lo in inner_lights:
        lo.data.color = (1.0, 1.0, 1.0)
        lo.data.energy = 240.0
    led_bsdf = mat_led.node_tree.nodes.get("Principled BSDF")
    led_bsdf.inputs["Base Color"].default_value = (1.0, 1.0, 1.0, 1.0)
    if "Emission" in led_bsdf.inputs:
        led_bsdf.inputs["Emission"].default_value = (1.0, 1.0, 1.0, 1.0)
    drum_bsdf = mat_drum.node_tree.nodes.get("Principled BSDF")
    drum_bsdf.inputs["Base Color"].default_value = (0.0, 0.0, 0.0, 1.0)
    drum_bsdf.inputs["Metallic"].default_value = 0.0
    drum_bsdf.inputs["Roughness"].default_value = 1.0
    if "Specular" in drum_bsdf.inputs:
        drum_bsdf.inputs["Specular"].default_value = 0.0

    mask_path = os.path.join(OUT_DIR, "render_light_mask.png")
    bpy.context.scene.render.filepath = mask_path
    bpy.ops.render.render(write_still=True)

    # Pass 3: Drumless mechanical internals + PCB backplane (for behind WebGL reels)
    for obj in bpy.data.objects:
        if obj.name.startswith(("ReelDrum_", "ReelRim_", "ReelSeam_")):
            obj.hide_render = True
    key_light.hide_render = False
    key_light.data.energy = 220.0
    for lo in inner_lights:
        lo.data.color = (0.75, 0.85, 0.95)
        lo.data.energy = 60.0
    bpy.context.scene.eevee.use_bloom = False

    internals_path = os.path.join(OUT_DIR, "render_internals.png")
    bpy.context.scene.render.filepath = internals_path
    bpy.ops.render.render(write_still=True)


if __name__ == "__main__":
    main()
