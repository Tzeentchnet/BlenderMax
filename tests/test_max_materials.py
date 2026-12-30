# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from source.max_materials import TextureResolver, clear_texture_cache  # noqa: E402


class TextureResolverTests(unittest.TestCase):
    def setUp(self):
        clear_texture_cache()
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.source_dir = root / "depot"
        self.source_dir.mkdir()
        self.max_file = self.source_dir / "scene.max"
        self.max_file.write_bytes(b"")
        self.beside = self.source_dir / "Wall_Diffuse.TGA"
        self.beside.write_bytes(b"")
        self.texture_dir = root / "override"
        self.texture_dir.mkdir()
        self.override = self.texture_dir / "wall_diffuse.tga"
        self.override.write_bytes(b"")

    def tearDown(self):
        self.tmp.cleanup()
        clear_texture_cache()

    def test_import_folder_checked_first_when_preferred(self):
        self.override.unlink()
        resolver = TextureResolver(
            str(self.max_file), str(self.texture_dir), prefer_source_directory=True
        )
        found = resolver.resolve(r"C:\artist\maps\wall_diffuse.tga")
        self.assertEqual(found.resolve(), self.beside.resolve())

    def test_texture_directory_wins_over_import_folder(self):
        resolver = TextureResolver(
            str(self.max_file), str(self.texture_dir), prefer_source_directory=True
        )
        found = resolver.resolve(r"C:\artist\maps\wall_diffuse.tga")
        self.assertEqual(found.resolve(), self.override.resolve())

    def test_texture_directory_subfolders_win_over_import_folder(self):
        self.override.unlink()
        nested = self.texture_dir / "walls" / "wall_diffuse.tga"
        nested.parent.mkdir()
        nested.write_bytes(b"")
        resolver = TextureResolver(
            str(self.max_file), str(self.texture_dir), prefer_source_directory=True
        )
        self.assertEqual(resolver.resolve("wall_diffuse.tga").resolve(), nested.resolve())

    def test_texture_directory_wins_without_preference(self):
        resolver = TextureResolver(str(self.max_file), str(self.texture_dir))
        found = resolver.resolve("wall_diffuse.tga")
        self.assertEqual(found.resolve(), self.override.resolve())

    def test_falls_back_when_missing_from_import_folder(self):
        other = self.texture_dir / "floor.tga"
        other.write_bytes(b"")
        resolver = TextureResolver(
            str(self.max_file), str(self.texture_dir), prefer_source_directory=True
        )
        self.assertEqual(resolver.resolve("floor.tga").resolve(), other.resolve())

    def test_relocates_stored_path_tail_under_scene_ancestors(self):
        # Scene copied from X:\Studio\Game\Level\Scenes to <tmp>\Level\Scenes.
        level = Path(self.tmp.name) / "Level"
        scene = level / "Scenes" / "Gunk" / "room.max"
        scene.parent.mkdir(parents=True)
        scene.write_bytes(b"")
        expected = level / "Textures" / "brick.bmp"
        expected.parent.mkdir()
        expected.write_bytes(b"")
        # A shorter tail that also exists must lose to the longer, more
        # specific one.
        decoy = scene.parent / "Textures" / "brick.bmp"
        decoy.parent.mkdir()
        decoy.write_bytes(b"")

        resolver = TextureResolver(str(scene), recursive=False)
        found = resolver.resolve(r"X:\Studio\Game\Level\Textures\brick.bmp")

        self.assertEqual(found.resolve(), expected.resolve())
        self.assertIsNone(resolver.resolve(r"X:\Studio\Game\Level\Textures\missing.bmp"))

    def test_udim_set_found_through_first_tile(self):
        for tile in (1001, 1002):
            (self.source_dir / ("Hull_%d.png" % tile)).write_bytes(b"")
        resolver = TextureResolver(str(self.max_file), recursive=False)
        found = resolver.resolve(r"D:\Old\Textures\hull_<UDIM>.png")
        self.assertEqual(found.parent.resolve(), self.source_dir.resolve())
        self.assertEqual(found.name.casefold(), "hull_<udim>.png")

    def test_udim_set_starting_past_1001(self):
        (self.source_dir / "deck.1003.tga").write_bytes(b"")
        (self.source_dir / "deck.1005.tga").write_bytes(b"")
        resolver = TextureResolver(str(self.max_file), recursive=False)
        found = resolver.resolve("deck.<UDIM>.tga")
        self.assertEqual(found.name, "deck.<UDIM>.tga")
        self.assertIsNone(resolver.resolve("absent.<UDIM>.tga"))

    def test_color_and_data_uses_do_not_share_an_image(self):
        import bpy

        for name in ("first.png", "second.png"):
            image = bpy.data.images.new(name, 4, 4)
            image.filepath_raw = str(self.source_dir / name)
            image.file_format = 'PNG'
            image.save()
            bpy.data.images.remove(image)
        resolver = TextureResolver(str(self.max_file), recursive=False)
        material = bpy.data.materials.new("both")
        self.addCleanup(bpy.data.materials.remove, material)
        material.use_nodes = True

        def use(name, data):
            image = resolver.load(name, data=data)
            material.node_tree.nodes.new('ShaderNodeTexImage').image = image
            return image

        before = set(bpy.data.images)
        for name, order in (("first.png", (False, True)), ("second.png", (True, False))):
            images = {data: use(name, data) for data in order}
            self.assertNotEqual(images[True], images[False])
            self.assertEqual(images[True].colorspace_settings.name, "Non-Color")
            self.assertEqual(images[False].colorspace_settings.name, "sRGB")
            for data in (True, False):
                self.assertEqual(use(name, data), images[data])
        added = set(bpy.data.images) - before
        self.assertEqual(len(added), 4)
        for image in added:
            bpy.data.images.remove(image)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
