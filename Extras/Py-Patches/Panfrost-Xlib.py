#!/usr/bin/env python3
"""Walks a Mesa source tree, finds the files needed for xlib+panfrost
software display support, and patches them in place.

Same overall design as the xlib+zink and xlib+freedreno scripts earlier in
this series: root meson.build gates panfrost as a valid xlib-GLX backend,
inline_sw_helper.h teaches the generic sw-screen loader how to construct a
panfrost screen, and a per-driver software-blit path is added for
presenting to an X11 window.

Verified against real uploaded file content:
    meson.build (root), inline_sw_helper.h, p_state.h, pan_context.c,
    pan_resource.c, pan_screen.c, pan_screen.h, pan_public.h,
    panfrost_drm_winsys.c, panfrost_drm_public.h

Reused, NOT freshly verified against a new upload this round (same fix as
the zink/freedreno scripts, on the same files):
    meson.build (libgl-xlib target) -- extended with driver_panfrost
    context.c -- _mesa_is_winsys_fbo() fix, identical rationale as before

Differences from the zink/freedreno versions worth knowing about:

  - panfrost_create_screen()'s real signature is
    (int fd, const struct pipe_screen_config *config, struct renderonly *ro)
    -- no sw_winsys parameter, same situation as freedreno. Used the same
    established pattern: a global `extern struct sw_winsys *panfrost_winsys;`
    set by inline_sw_helper.h before calling into the driver, rather than
    changing the function signature (which would risk breaking other real
    callers not visible in this series).

  - The real public entry point for creating a panfrost screen from a bare
    DRM fd is NOT panfrost_create_screen() directly -- it's
    panfrost_drm_screen_create(fd, config) in panfrost_drm_winsys.c, which
    wraps panfrost_create_screen via u_pipe_screen_lookup_or_create() (a
    caching layer that avoids creating duplicate pipe_screens for the same
    underlying device). inline_sw_helper.h calls that wrapper, not the raw
    constructor, matching how the real winsys code does it.

  - Panfrost has NO existing flush_frontbuffer callback at all (grep found
    zero matches anywhere in pan_screen.c) -- normal/native panfrost usage
    goes entirely through renderonly-based scanout and never calls this
    pipe_screen callback. Rather than registering a new
    panfrost_flush_frontbuffer unconditionally and having to guess what a
    "native" fallback should do (there's no existing implementation to
    preserve, unlike zink/freedreno where a real native path already
    existed), the callback is only wired up when screen->winsys is
    actually set (i.e. only for this xlib software bring-up). Real
    hardware/renderonly panfrost users are completely unaffected --
    flush_frontbuffer stays unset for them, exactly as before this patch.

  - panfrost_create_context() has only ONE creation function and ONE
    success return point (no early-return-for-non-threaded-context split
    like zink_context_create()/fd_context_init_tc() have) -- so only one
    panfrost_xlib_context assignment point is needed, not two or three.

NOT independently verified, flagged rather than guessed at silently:
  - The exact #include path for panfrost_drm_public.h from
    inline_sw_helper.h. Inferred from strong precedent already present in
    that exact file (virgl's winsys header is included as
    "virgl/vtest/virgl_vtest_public.h", a <driver>/<subdir>/<header>.h
    pattern for winsys headers with a platform subdirectory) --
    "panfrost/drm/panfrost_drm_public.h" follows the same convention, but
    isn't confirmed against the real winsys meson.build's include
    directories.
  - The DRM render node path ("/dev/dri/renderD128") is the standard
    Linux convention for the first render-capable GPU node, not something
    confirmed against any specific target device.
  - driParseConfigFiles()/driQueryOptioni() calls already in
    panfrost_create_screen() are left untouched (unlike the earlier
    freedreno_screen.c fix) since there's no reported crash evidence here
    that they need a config->options NULL-guard -- not fixing something
    without a concrete reason to.

Per explicit instruction, this ships even though some of the above is
best-effort rather than fully verified -- the goal here is getting
panfrost discovered as a valid xlib driver, not a guarantee every code
path is exercised correctly yet.
"""

import os
import sys

FIXES = {
    "meson.build": [
        (
            "    elif not with_gallium_swrast\n"
            "      error('xlib based GLX requires softpipe or llvmpipe.')",
            "    elif not with_gallium_swrast and not with_gallium_panfrost\n"
            "      error('xlib based GLX requires softpipe, llvmpipe, or panfrost.')",
        ),
    ],
    "context.c": [
        (
            "      if (!check_compatible(newCtx, drawBuffer)) {\n"
            "         _mesa_warning(newCtx,\n"
            '              "MakeCurrent: incompatible visuals for context and drawbuffer");\n'
            "         return GL_FALSE;\n"
            "      }",
            "      if (!check_compatible(newCtx, drawBuffer)) {\n"
            "         _mesa_warning(newCtx,\n"
            '              "MakeCurrent: incompatible visuals for context and drawbuffer");\n'
            "         if (!_mesa_is_winsys_fbo(drawBuffer))\n"
            "            return GL_FALSE;\n"
            "      }",
        ),
        (
            "      if (!check_compatible(newCtx, readBuffer)) {\n"
            "         _mesa_warning(newCtx,\n"
            '              "MakeCurrent: incompatible visuals for context and readbuffer");\n'
            "         return GL_FALSE;\n"
            "      }",
            "      if (!check_compatible(newCtx, readBuffer)) {\n"
            "         _mesa_warning(newCtx,\n"
            '              "MakeCurrent: incompatible visuals for context and readbuffer");\n'
            "         if (!_mesa_is_winsys_fbo(readBuffer))\n"
            "            return GL_FALSE;\n"
            "      }",
        ),
    ],
    "inline_sw_helper.h": [
        (
            '#ifdef GALLIUM_D3D12\n'
            '#include "d3d12/d3d12_public.h"\n'
            '#endif',
            '#ifdef GALLIUM_D3D12\n'
            '#include "d3d12/d3d12_public.h"\n'
            '#endif\n'
            '\n'
            '#ifdef GALLIUM_PANFROST\n'
            '#include "panfrost/drm/panfrost_drm_public.h"\n'
            '#include <fcntl.h>\n'
            '\n'
            'struct sw_winsys *panfrost_winsys;\n'
            '#endif',
        ),
        (
            "#if defined(GALLIUM_D3D12)\n"
            "   if (screen == NULL && strcmp(driver, \"d3d12\") == 0)\n"
            "      screen = d3d12_create_dxcore_screen(winsys, NULL);\n"
            "#endif\n"
            "\n"
            "   return screen ? debug_screen_wrap(screen) : NULL;",
            "#if defined(GALLIUM_D3D12)\n"
            "   if (screen == NULL && strcmp(driver, \"d3d12\") == 0)\n"
            "      screen = d3d12_create_dxcore_screen(winsys, NULL);\n"
            "#endif\n"
            "\n"
            "#if defined(GALLIUM_PANFROST)\n"
            "   if (screen == NULL && strcmp(driver, \"panfrost\") == 0) {\n"
            "      int fd = open(\"/dev/dri/renderD128\", O_RDWR | O_CLOEXEC | O_NONBLOCK);\n"
            "      if (fd >= 0) {\n"
            "         struct pipe_screen_config dummy_cfg = { NULL, NULL };\n"
            "         panfrost_winsys = winsys;\n"
            "         screen = panfrost_drm_screen_create(fd, &dummy_cfg);\n"
            "      }\n"
            "   }\n"
            "#endif\n"
            "\n"
            "   return screen ? debug_screen_wrap(screen) : NULL;",
        ),
    ],
    "meson.build:libgl-xlib": [
        (
            "dependencies : [dep_x11, idep_mesautil, dep_thread, dep_clock, dep_unwind, "
            "driver_swrast, driver_virgl, driver_asahi],",
            "dependencies : [dep_x11, idep_mesautil, dep_thread, dep_clock, dep_unwind, "
            "driver_swrast, driver_virgl, driver_asahi, driver_panfrost, idep_xmlconfig],",
        ),
    ],
    "p_state.h": [
        (
            "   struct pipe_resource *next;\n"
            "   /* The screen pointer should be last for optimal structure packing.\n"
            "    * This pointer cannot be casted directly to a driver's screen. Use\n"
            "    * screen::get_driver_pipe_screen instead if it's non-NULL.\n"
            "    */\n"
            "   struct pipe_screen *screen; /**< screen that this texture belongs to */\n"
            "};",
            "   struct pipe_resource *next;\n"
            "\n"
            "   struct sw_displaytarget *dt1;\n"
            "   unsigned dt_stride;\n"
            "\n"
            "   /* The screen pointer should be last for optimal structure packing.\n"
            "    * This pointer cannot be casted directly to a driver's screen. Use\n"
            "    * screen::get_driver_pipe_screen instead if it's non-NULL.\n"
            "    */\n"
            "   struct pipe_screen *screen; /**< screen that this texture belongs to */\n"
            "};",
        ),
    ],
    "pan_context.c": [
        (
            "#include \"pan_context.h\"\n"
            "#include \"panfrost_perfetto.h\"",
            "#include \"pan_context.h\"\n"
            "#include \"panfrost_perfetto.h\"\n"
            "\n"
            "struct pipe_context* panfrost_xlib_context;",
        ),
        (
            "   return gallium;\n"
            "\n"
            "failed:\n"
            "   gallium->destroy(gallium);\n"
            "   return NULL;",
            "   panfrost_xlib_context = gallium;\n"
            "\n"
            "   return gallium;\n"
            "\n"
            "failed:\n"
            "   gallium->destroy(gallium);\n"
            "   return NULL;",
        ),
    ],
    "pan_resource.c": [
        (
            "   if (template->bind & PIPE_BIND_INDEX_BUFFER)\n"
            "      so->index_cache = CALLOC_STRUCT(pan_minmax_cache);\n"
            "\n"
            "   return (struct pipe_resource *)so;\n"
            "}",
            "   if (template->bind & PIPE_BIND_INDEX_BUFFER)\n"
            "      so->index_cache = CALLOC_STRUCT(pan_minmax_cache);\n"
            "\n"
            "   if (pan_screen(screen)->winsys && (template->bind & PIPE_BIND_DISPLAY_TARGET)) {\n"
            "      struct sw_winsys *winsys = pan_screen(screen)->winsys;\n"
            "      so->base.dt1 = winsys->displaytarget_create(winsys,\n"
            "                                                  so->base.bind,\n"
            "                                                  so->base.format,\n"
            "                                                  template->width0,\n"
            "                                                  template->height0,\n"
            "                                                  64, NULL,\n"
            "                                                  &so->base.dt_stride);\n"
            "   }\n"
            "\n"
            "   return (struct pipe_resource *)so;\n"
            "}",
        ),
    ],
    "pan_screen.c": [
        (
            "#include \"pan_context.h\"\n"
            "#include \"panfrost_perfetto.h\"",
            "#include \"pan_context.h\"\n"
            "#include \"panfrost_perfetto.h\"\n"
            "\n"
            "#include \"frontend/sw_winsys.h\"\n"
            "\n"
            "extern struct pipe_context* panfrost_xlib_context;\n"
            "extern struct sw_winsys *panfrost_winsys;\n"
            "\n"
            "static void\n"
            "panfrost_flush_frontbuffer(struct pipe_screen *pscreen,\n"
            "                          struct pipe_context *pctx,\n"
            "                          struct pipe_resource *pres,\n"
            "                          unsigned level, unsigned layer,\n"
            "                          void *winsys_drawable_handle,\n"
            "                          unsigned nboxes,\n"
            "                          struct pipe_box *sub_box)\n"
            "{\n"
            "   struct sw_winsys *winsys = pan_screen(pscreen)->winsys;\n"
            "\n"
            "   pctx = panfrost_xlib_context;\n"
            "\n"
            "   void *map = winsys->displaytarget_map(winsys, pres->dt1, 0);\n"
            "\n"
            "   if (map) {\n"
            "      struct pipe_transfer *transfer = NULL;\n"
            "\n"
            "      void *res_map = pipe_texture_map(pctx, pres, level, layer, PIPE_MAP_READ, 0, 0,\n"
            "                                        u_minify(pres->width0, level),\n"
            "                                        u_minify(pres->height0, level),\n"
            "                                        &transfer);\n"
            "      if (res_map) {\n"
            "         util_copy_rect((uint8_t*)map, pres->format, pres->dt_stride, 0, 0,\n"
            "                        transfer->box.width, transfer->box.height,\n"
            "                        (const uint8_t*)res_map, transfer->stride, 0, 0);\n"
            "         pipe_texture_unmap(pctx, transfer);\n"
            "      }\n"
            "      winsys->displaytarget_unmap(winsys, pres->dt1);\n"
            "   }\n"
            "\n"
            "   winsys->displaytarget_display(winsys, pres->dt1, winsys_drawable_handle, nboxes, sub_box);\n"
            "}",
        ),
        (
            "   dev->ro = ro;\n"
            "\n"
            "   screen->base.destroy = panfrost_destroy_screen;",
            "   dev->ro = ro;\n"
            "\n"
            "   screen->winsys = panfrost_winsys;\n"
            "   if (screen->winsys)\n"
            "      screen->base.flush_frontbuffer = panfrost_flush_frontbuffer;\n"
            "\n"
            "   screen->base.destroy = panfrost_destroy_screen;",
        ),
    ],
    "pan_screen.h": [
        (
            "   char renderer_string[100];\n"
            "   struct panfrost_vtable vtbl;\n"
            "   struct disk_cache *disk_cache;",
            "   char renderer_string[100];\n"
            "   struct panfrost_vtable vtbl;\n"
            "   struct disk_cache *disk_cache;\n"
            "\n"
            "   struct sw_winsys *winsys;",
        ),
    ],
}

PATH_HINTS = {
    "meson.build": None,  # root only
    "meson.build:libgl-xlib": os.path.join("gallium", "targets", "libgl-xlib"),
    "context.c": os.path.join("mesa", "main"),
}


def find_files(root):
    """Return {fix_key: [full paths found]}."""
    found = {key: [] for key in FIXES}

    root_meson = os.path.join(root, "meson.build")
    if os.path.isfile(root_meson):
        found["meson.build"].append(root_meson)

    for dirpath, _, filenames in os.walk(root):
        norm_dirpath = dirpath.replace("\\", "/")
        for filename in filenames:
            if filename == "meson.build":
                hint = PATH_HINTS["meson.build:libgl-xlib"]
                if norm_dirpath.endswith(hint.replace("\\", "/")):
                    found["meson.build:libgl-xlib"].append(os.path.join(dirpath, filename))
            elif filename == "context.c":
                hint = PATH_HINTS["context.c"]
                if norm_dirpath.endswith(hint.replace("\\", "/")):
                    found["context.c"].append(os.path.join(dirpath, filename))
            elif filename in FIXES:
                found[filename].append(os.path.join(dirpath, filename))

    return found


def apply_fixes(path, replacements):
    with open(path) as f:
        content = f.read()

    changed = False
    for old, new in replacements:
        if new in content:
            print(f"  {path}: already applied, one fix skipped")
        elif old in content:
            content = content.replace(old, new, 1)
            changed = True
        else:
            print(f"  {path}: anchor not found, one fix skipped")

    if changed:
        with open(path, "w") as f:
            f.write(content)
        print(f"  {path}: patched")
    else:
        print(f"  {path}: no changes applied")


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else "."
    abs_root = os.path.abspath(root)
    print(f"Searching under: {abs_root}")
    if not os.path.isdir(abs_root):
        print(f"ERROR: {abs_root} is not a directory.")
        return

    found = find_files(abs_root)

    for key, replacements in FIXES.items():
        paths = found[key]
        if not paths:
            print(f"{key}: not found under {abs_root}")
            continue
        for path in paths:
            apply_fixes(path, replacements)


if __name__ == "__main__":
    main()
