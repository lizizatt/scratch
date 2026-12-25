"""Offline contract and mesh tests; live USGS requests are checked separately."""
import struct
import json
import tempfile
import unittest
from types import SimpleNamespace
from collections import Counter
from pathlib import Path
from unittest.mock import patch

import numpy as np
import requests
import shapely
from pyproj import Geod, Transformer
from shapely.geometry import Polygon, box, mapping

import web
from address_to_stl import NOAA_BAY_DELTA, build_dsm, clipped_heightfield_solid, footprint_polygon, generate_model, heightfield_solid, main, noaa_coverage, project_candidates, project_source_info, square_crs, supported_returns, survey_year, write_stl


def geographic_footprint(offsets, lat=37, lon=-122):
    x, y = np.asarray(offsets).T
    lng, latitude = Transformer.from_crs(square_crs(lat, lon), 4326, always_xy=True).transform(x, y)
    return np.column_stack([lng, latitude]).tolist()


class MeshTests(unittest.TestCase):
    def test_isolated_noise_is_removed_without_flattening_roofs_or_sparse_returns(self):
        x, y = np.meshgrid(np.arange(30.), np.arange(30.))
        terrain = np.column_stack([x.ravel(), y.ravel(), (x * .1).ravel()])
        rx, ry = np.meshgrid(np.arange(3.), np.arange(3.))
        roof = np.column_stack([rx.ravel(), ry.ravel(), np.full(9, 150.)])
        noisy = np.array([[10., 10., 450.], [10., 10., -200.]])
        cloud = np.concatenate([terrain, roof, noisy])
        mask = supported_returns(*cloud.T, 1)
        self.assertTrue(mask[:-2].all())
        self.assertFalse(mask[-2:].any())
        sparse = np.array([[0., 0., 400.], [200., 200., 0.]])
        self.assertTrue(supported_returns(*sparse.T, 1).all())

    def test_mixed_density_preserves_a_sparsely_sampled_slope(self):
        x, y = np.meshgrid(np.arange(100.) * .1, np.arange(100.) * .1)
        dense = np.column_stack([x.ravel(), y.ravel(), np.zeros(x.size)])
        sx, sy = np.meshgrid(np.arange(5.) * 30 + 100, np.arange(5.) * 30)
        sparse = np.column_stack([sx.ravel(), sy.ravel(), (sx * .4).ravel()])
        cloud = np.concatenate([dense, sparse, [[5., 5., 450.]]])
        mask = supported_returns(*cloud.T, 1)
        self.assertTrue(mask[:-1].all())
        self.assertFalse(mask[-1])

    def test_near_boundary_returns_populate_both_boundary_vertices(self):
        x, y = np.meshgrid([0.1, 1., 1.9], [0.1, 1., 1.9])
        z = x + y
        grid = build_dsm(x.ravel(), y.ravel(), z.ravel(), 0, 0, 3, 3, 1)
        np.testing.assert_allclose(grid, z)

    def test_solid_is_closed_outward_and_has_requested_footprint(self):
        h = np.array([[0., 1., 2.], [3., 4., 2.], [0., 1., 2.]])
        tris = heightfield_solid(h, 60, 2)
        edges = Counter()
        for triangle in tris:
            for i in range(3):
                a, b = tuple(triangle[i]), tuple(triangle[(i + 1) % 3])
                edges[a, b] += 1
        self.assertTrue(all(count == edges[b, a] == 1 for (a, b), count in edges.items()))
        self.assertGreater(np.einsum('ij,ij->i', tris[:, 0], np.cross(tris[:, 1], tris[:, 2])).sum(), 0)
        np.testing.assert_allclose(np.ptp(tris.reshape(-1, 3), axis=0), [120, 120, 6])
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'terrain.stl'
            write_stl(target, tris)
            data = target.read_bytes()
            self.assertEqual(struct.unpack('<I', data[80:84])[0], len(tris))
            self.assertEqual(len(data), 84 + 50 * len(tris))

    @patch('address_to_stl.project_candidates', return_value=['https://example.test/lidar'])
    @patch('address_to_stl.Ept')
    def test_generation_width_is_exact_even_with_nondivisible_resolution(self, ept, _pick):
        instance = ept.return_value
        instance.crs, instance.unit = 3857, 1
        instance.nodes.return_value = ['0-0-0-0']
        cx, cy = Transformer.from_crs(4326, 3857, always_xy=True).transform(-122, 37)
        instance.points.return_value = (np.array([cx]), np.array([cy]), np.array([10.]))
        tris, info = generate_model(37, -122, radius=25, res=4, size=120)
        np.testing.assert_allclose(np.ptp(tris.reshape(-1, 3), axis=0)[:2], [120, 120])
        self.assertEqual(info['height_mm'], 2)
        self.assertEqual(info['points'], 1)

    @patch('address_to_stl.project_candidates', return_value=['rotated-survey'])
    @patch('address_to_stl.Ept')
    def test_output_is_a_ground_meter_square_with_true_north_along_positive_y(self, ept, _projects):
        # Independent geodesic references, sampled in a converging UTM grid.
        east, north = np.meshgrid([-25., 0., 25.], [-25., 0., 25.])
        azimuth = np.degrees(np.arctan2(east.ravel(), north.ravel()))
        distance = np.hypot(east, north).ravel()
        lon, lat, _ = Geod(ellps='WGS84').fwd(np.full(9, -122.), np.full(9, 37.), azimuth, distance)
        x, y = Transformer.from_crs(4326, 32610, always_xy=True).transform(lon, lat)
        instance = ept.return_value
        instance.crs, instance.unit = 32610, 1
        instance.nodes.return_value = ['tile']
        instance.points.return_value = (x, y, 20 + north.ravel() / 5)
        tris, info = generate_model(37, -122, radius=25, res=25, size=120, progress=lambda _: None)
        vertices = tris.reshape(-1, 3)
        np.testing.assert_allclose(np.ptp(vertices, axis=0), [120, 120, 38], atol=1e-6)
        self.assertEqual(vertices[np.isclose(vertices[:, 1], 0), 2].max(), 2)
        self.assertEqual(vertices[np.isclose(vertices[:, 1], 120), 2].max(), 38)
        self.assertEqual(info['north_axis'], '+Y')
        self.assertEqual(info['filled_fraction'], 0)


class FootprintTests(unittest.TestCase):
    def test_angled_and_concave_shapes_are_closed_outward_without_extra_base(self):
        shapes = [
            [(0, 0), (100, 0), (80, 70), (20, 100)],
            [(0, 0), (100, 0), (25, 25), (0, 100)],
            [(0, 100), (25, 25), (100, 0), (0, 0)],
            [(0, 0), (100, 1), (99, 2), (1, 1)],
        ]
        for corners in shapes:
            with self.subTest(corners=corners):
                polygon = Polygon(corners)
                x0, y0, x1, y1 = polygon.bounds
                xs, ys = np.linspace(x0, x1, 13), np.linspace(y0, y1, 11)
                X, Y = np.meshgrid(xs, ys)
                h = 1 + (X - x0) * .01 + (Y - y0) * .02
                tris = clipped_heightfield_solid(h, polygon, xs, ys, 1)
                edges = Counter()
                for tri in tris:
                    for i in range(3):
                        edges[tuple(tri[i]), tuple(tri[(i + 1) % 3])] += 1
                self.assertTrue(all(count == edges[b, a] == 1 for (a, b), count in edges.items()))
                volume = np.einsum('ij,ij->i', tris[:, 0], np.cross(tris[:, 1], tris[:, 2])).sum() / 6
                expected = polygon.area * (3 + (polygon.centroid.x - x0) * .01 + (polygon.centroid.y - y0) * .02)
                np.testing.assert_allclose(volume, expected, rtol=1e-6)
                top = tris[(tris[:, :, 2] > 0).all(axis=1)]
                outline = shapely.union_all(shapely.polygons(top[:, :, :2] + [x0, y0]))
                self.assertLess(outline.symmetric_difference(polygon).area, 1e-3)

    def test_small_corner_drags_have_no_degenerate_faces_in_the_stl(self):
        for shift in (1e-3, 1e-5, 1e-7):
            polygon = Polygon([(0, 0), (300, shift), (373, 320), (0, 300)])
            xs, ys = np.linspace(0, 373, 188), np.linspace(0, 320, 161)
            X, Y = np.meshgrid(xs, ys)
            tris = clipped_heightfield_solid(1 + X * .2 + Y * .3, polygon, xs, ys, 120 / 373)
            with tempfile.TemporaryDirectory() as directory:
                target = Path(directory) / 'edited.stl'
                write_stl(target, tris)
                records = np.frombuffer(target.read_bytes(), dtype=[('n', '<f4', 3), ('v', '<f4', (3, 3)), ('a', '<u2')], offset=84)
                exported = records['v'].astype(float)
            cross = np.cross(exported[:, 1] - exported[:, 0], exported[:, 2] - exported[:, 0])
            self.assertTrue((np.linalg.norm(cross, axis=1) > 0).all(), shift)
            vertices, indices = np.unique(exported.reshape(-1, 3), axis=0, return_inverse=True)
            ids = indices.reshape(-1, 3)
            edges = np.concatenate([ids[:, [0, 1]], ids[:, [1, 2]], ids[:, [2, 0]]])
            directed, counts = np.unique(edges, axis=0, return_counts=True)
            self.assertTrue((counts == 1).all(), shift)
            np.testing.assert_array_equal(directed, np.unique(edges[:, ::-1], axis=0))

    @patch('address_to_stl.project_candidates', return_value=['survey'])
    @patch('address_to_stl.Ept')
    def test_generation_uses_only_returns_in_the_shape_and_preserves_north(self, ept, _projects):
        footprint = geographic_footprint([(-25, -25), (25, -25), (0, 0), (-25, 25)])
        xy = np.array([[-20., -20.], [-20., 20.], [10., -20.], [20., 20.]])
        x, y = Transformer.from_crs(square_crs(37, -122), 3857, always_xy=True).transform(*xy.T)
        survey = ept.return_value
        survey.crs, survey.unit = 3857, 1
        survey.nodes.return_value = ['tile']
        survey.points.return_value = (x, y, np.array([10., 20., 15., 999.]))
        tris, info = generate_model(37, -122, res=4, footprint=footprint, progress=lambda _: None)
        self.assertEqual(info['points'], 3)
        self.assertEqual(info['north_axis'], '+Y')
        self.assertEqual(info['footprint'], footprint)
        self.assertAlmostEqual(info['relief_m'], 10)
        self.assertAlmostEqual(info['width_mm'], 120, places=6)
        self.assertAlmostEqual(info['depth_mm'], 120, places=6)
        north = tris[:, :, 1] > 100
        south = tris[:, :, 1] < 10
        self.assertGreater(tris[:, :, 2][north].max(), tris[:, :, 2][south].max())

    @patch('address_to_stl.project_candidates', return_value=[])
    def test_empty_shape_still_exports_its_exact_outline_as_a_flat_base(self, _projects):
        footprint = geographic_footprint([(-25, -10), (25, -10), (10, 10), (-10, 10)])
        tris, info = generate_model(37, -122, res=4, footprint=footprint, progress=lambda _: None)
        np.testing.assert_allclose(np.ptp(tris.reshape(-1, 3), axis=0), [120, 48, 2], atol=1e-6)
        self.assertEqual(info['points'], 0)
        self.assertEqual(info['filled_fraction'], 1)


class CoverageTests(unittest.TestCase):
    def survey(self, keys=('tile',), empty=False):
        cx, cy = Transformer.from_crs(4326, 3857, always_xy=True).transform(-122, 37)
        arrays = tuple(np.array([]) for _ in range(3)) if empty else (np.array([cx]), np.array([cy]), np.array([10.]))
        return SimpleNamespace(crs=3857, unit=1, nodes=lambda *a, **kw: list(keys), points=lambda *a: arrays)

    def test_partial_surface_preserves_returns_and_fills_gaps(self):
        grid, fraction = build_dsm(np.array([0., 2.]), np.array([0., 2.]), np.array([10., 20.]), 0, 0, 3, 3, 1, with_coverage=True)
        self.assertEqual(grid[0, 0], 10)
        self.assertEqual(grid[2, 2], 20)
        self.assertTrue(np.isfinite(grid).all())
        self.assertAlmostEqual(fraction, 7 / 9)

    def test_empty_surface_is_a_flat_base_with_explicit_coverage(self):
        grid, fraction = build_dsm(*[np.array([])] * 3, 0, 0, 3, 3, 1, with_coverage=True)
        np.testing.assert_array_equal(grid, np.zeros((3, 3)))
        self.assertEqual(fraction, 1)

    @patch('address_to_stl.project_boundaries')
    def test_survey_intersecting_only_the_edge_of_the_square_is_considered(self, boundaries):
        boundaries.return_value = [dict(geometry=mapping(box(.0001, -.0001, .0005, .0001)), properties=dict(name='Coast_2020', count=2000000, url='https://example.test/coast/ept.json'))]
        self.assertEqual(project_candidates(0, 0), [])
        self.assertEqual(project_candidates(0, 0, radius=100), ['https://example.test/coast'])

    @patch('address_to_stl.project_candidates', return_value=['too_dense', 'usable'])
    @patch('address_to_stl.Ept')
    def test_survey_exceeding_tile_budget_falls_back_to_next_candidate(self, ept, _projects):
        dense = self.survey()
        def over_budget(*_args, **_kw):
            raise ValueError('This area needs too much lidar data. Try a smaller area or coarser detail.')
        dense.nodes = over_budget
        ept.side_effect = [dense, self.survey()]
        _tris, info = generate_model(37, -122, radius=25, res=4, max_nodes=256, progress=lambda _: None)
        self.assertEqual(info['project'], 'usable')
        self.assertEqual(info['points'], 1)
        ept.side_effect = [dense, dense]
        with self.assertRaisesRegex(ValueError, 'too much lidar data'):
            generate_model(37, -122, radius=25, res=4, max_nodes=256, progress=lambda _: None)

    @patch('address_to_stl.project_candidates', return_value=['empty', 'usable'])
    @patch('address_to_stl.Ept')
    def test_empty_survey_falls_back_to_another_overlapping_survey(self, ept, _projects):
        ept.side_effect = [self.survey(empty=True), self.survey()]
        tris, info = generate_model(37, -122, radius=25, res=4, progress=lambda _: None)
        self.assertEqual(info['project'], 'usable')
        self.assertEqual(info['points'], 1)
        self.assertGreater(info['filled_fraction'], 0)
        self.assertTrue(np.isfinite(tris).all())

    @patch('address_to_stl.project_boundaries')
    def test_full_coverage_beats_a_newer_edge_only_survey(self, boundaries):
        boundaries.return_value = [
            dict(geometry=mapping(box(.0007, -.001, .002, .001)), properties=dict(name='Edge_2024', count=9000000, url='https://example.test/edge/ept.json')),
            dict(geometry=mapping(box(-.002, -.002, .002, .002)), properties=dict(name='Full_2010', count=2000000, url='https://example.test/full/ept.json')),
        ]
        self.assertEqual(project_candidates(0, 0, 100), ['https://example.test/full', 'https://example.test/edge'])

    def test_survey_year_parses_usgs_work_unit_codes_and_four_digit_years(self):
        cases = {
            'CA_SanFrancisco_1_B23': 2023,
            'CA_CaliforniaGaps_3_B23': 2023,
            'CA_NorthernCA_1_B22': 2022,
            'CA_NorthCoastRanges_2_B23': 2023,
            'CA_SolanoCounty_1_A23': 2023,
            'AK_EMRI_1_D24': 2024,
            'CA_SanDiego_2015_C17_1': 2017,
            'CA_AlamedaCo_2_2021': 2021,
            'USGS_LPC_CA_Sonoma_A4_2013_LAS_2017': 2017,
            'ARRA-CA_GoldenGate_2010': 2010,
            'IA_FullState': 0,
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(survey_year(name), expected)

    @patch('address_to_stl.noaa_coverage', return_value=0.0)
    @patch('address_to_stl.project_boundaries')
    def test_work_unit_coded_surveys_outrank_older_four_digit_scans(self, boundaries, _noaa):
        area = mapping(box(-122.5, 37.7, -122.3, 37.85))
        boundaries.return_value = [
            dict(geometry=area, properties=dict(name='ARRA-CA_GoldenGate_2010', count=5000000, url='https://example.test/2010/ept.json')),
            dict(geometry=area, properties=dict(name='USGS_LPC_CA_NoCAL_Wildfires_B5b_2018', count=9000000, url='https://example.test/2018/ept.json')),
            dict(geometry=area, properties=dict(name='CA_SanFrancisco_1_B23', count=3000000, url='https://example.test/b23/ept.json')),
        ]
        self.assertEqual(
            project_candidates(37.77, -122.48, radius=100),
            ['https://example.test/b23', 'https://example.test/2018', 'https://example.test/2010'],
        )

    @patch('address_to_stl.noaa_coverage')
    @patch('address_to_stl.project_boundaries')
    def test_noaa_2025_ranks_by_coverage_then_beats_older_usgs(self, boundaries, noaa_cov):
        area = mapping(box(-122.5, 37.7, -122.2, 37.9))
        boundaries.return_value = [
            dict(geometry=area, properties=dict(name='CA_SanFrancisco_1_B23', count=5000000, url='https://example.test/b23/ept.json')),
        ]
        noaa_cov.return_value = 1.0
        self.assertEqual(
            project_candidates(37.8052, -122.2726, radius=150),
            [NOAA_BAY_DELTA['url'], 'https://example.test/b23'],
        )
        noaa_cov.return_value = 0.4
        self.assertEqual(
            project_candidates(37.8052, -122.2726, radius=150),
            ['https://example.test/b23', NOAA_BAY_DELTA['url']],
        )

    @patch('address_to_stl.noaa_index', side_effect=requests.ConnectionError('noaa down'))
    @patch('address_to_stl.project_boundaries')
    def test_noaa_outage_falls_back_to_usgs_and_usgs_outage_uses_noaa_when_covered(self, boundaries, _noaa_idx):
        area = mapping(box(-122.5, 37.7, -122.2, 37.9))
        boundaries.return_value = [
            dict(geometry=area, properties=dict(name='CA_AlamedaCo_2_2021', count=5000000, url='https://example.test/alameda/ept.json')),
        ]
        self.assertEqual(project_candidates(37.8052, -122.2726, radius=150), ['https://example.test/alameda'])
        boundaries.side_effect = requests.ConnectionError('usgs down')
        with patch('address_to_stl.noaa_coverage', return_value=1.0):
            self.assertEqual(project_candidates(37.8052, -122.2726, radius=150), [NOAA_BAY_DELTA['url']])
        with patch('address_to_stl.noaa_coverage', return_value=0.0):
            with self.assertRaises(requests.ConnectionError):
                project_candidates(37.8052, -122.2726, radius=150)

    def test_noaa_coverage_uses_octree_cells_in_projected_crs(self):
        crs = 6339
        cx, cy = Transformer.from_crs(4326, crs, always_xy=True).transform(-122.2726, 37.8052)
        # Single depth-1 cell covering [cx - 500, cx + 500] x [cy - 500, cy + 500]
        bounds = [cx - 500, cy - 500, 0, cx + 1500, cy + 1500, 2000]
        with patch('address_to_stl.noaa_index', return_value=(crs, bounds, ((1, 0, 0),))):
            inside = box(-122.273, 37.8048, -122.272, 37.8056)
            outside = box(-122.25, 37.82, -122.24, 37.83)
            self.assertEqual(noaa_coverage(inside), 1.0)
            self.assertEqual(noaa_coverage(outside), 0.0)
        self.assertEqual(project_source_info(NOAA_BAY_DELTA['url']), ('NOAA', NOAA_BAY_DELTA['label']))
        self.assertEqual(
            project_source_info('https://s3-us-west-2.amazonaws.com/usgs-lidar-public/CA_SanFrancisco_1_B23'),
            ('USGS', 'USGS 3DEP · CA_SanFrancisco_1_B23'),
        )

    @patch('address_to_stl.project_candidates', return_value=[])
    def test_no_coverage_still_exports_a_labeled_flat_printable_base(self, _projects):
        tris, info = generate_model(37, -122, radius=25, res=4, progress=lambda _: None)
        self.assertEqual(info['points'], 0)
        self.assertIsNone(info['project'])
        self.assertEqual(info['filled_fraction'], 1)
        np.testing.assert_allclose(np.ptp(tris.reshape(-1, 3), axis=0), [120, 120, 2])

    @patch('address_to_stl.geocode', return_value=(37, -122))
    @patch('address_to_stl.generate_model', return_value=(None, {'points': 0}))
    def test_cli_does_not_replace_existing_stl_with_an_empty_base(self, _generate, _geocode):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'saved.stl'
            output.write_bytes(b'existing terrain')
            with patch('sys.argv', ['address_to_stl.py', 'Oakland', '-o', str(output)]):
                with self.assertRaisesRegex(SystemExit, 'left unchanged'):
                    main()
            self.assertEqual(output.read_bytes(), b'existing terrain')

    @patch('address_to_stl.project_candidates', return_value=['survey'])
    @patch('address_to_stl.Ept')
    def test_failed_tile_preserves_other_tiles_but_a_service_outage_is_not_flat_terrain(self, ept, _projects):
        survey = self.survey(keys=['missing', 'usable'])
        read = survey.points
        def points(key, *args):
            if key == 'missing':
                raise requests.HTTPError('unavailable tile')
            return read(key, *args)
        survey.points = points
        ept.return_value = survey
        _tris, info = generate_model(37, -122, radius=25, res=4, progress=lambda _: None)
        self.assertEqual(info['points'], 1)
        self.assertEqual(info['failed_tiles'], 1)
        survey.nodes = lambda *a, **kw: ['missing']
        with self.assertRaisesRegex(ValueError, 'service unavailable'):
            generate_model(37, -122, radius=25, res=4, progress=lambda _: None)


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.old_data = web.DATA
        web.DATA = Path(self.directory.name)
        web.jobs.clear()
        self.client = web.app.test_client()
        self.submit = patch.object(web.pool, 'submit').start()
        self.options = dict(lat=37.8052, lon=-122.2726, radius=150, res=2)

    def tearDown(self):
        patch.stopall()
        web.DATA = self.old_data
        web.jobs.clear()
        self.directory.cleanup()

    def test_rejects_invalid_and_excessive_work_before_queuing(self):
        for change in ({'lat':True}, {'lon':float('nan')}, {'radius':2001}, {'radius':400, 'res':1}, {'vegetation':'false'}, {'res':0}):
            response = self.client.post('/api/models', json=self.options | change)
            self.assertEqual(response.status_code, 400, response.json)
        self.assertEqual(self.client.post('/api/models', json=[]).status_code, 400)
        self.submit.assert_not_called()

    def test_queue_is_bounded_and_download_waits_for_ready(self):
        first = self.client.post('/api/models', json=self.options)
        self.assertEqual(first.status_code, 202)
        job_id = first.json['id']
        self.assertEqual(self.client.get(f'/api/models/{job_id}').json['status'], 'queued')
        self.assertEqual(self.client.get(f'/api/models/{job_id}/model.stl').status_code, 409)
        self.assertEqual(self.client.post('/api/models', json=self.options).status_code, 202)
        self.assertEqual(self.client.post('/api/models', json=self.options).status_code, 429)

    def test_rejects_invalid_shapes_and_excessive_footprints_before_queuing(self):
        footprint = geographic_footprint([(-100, -100), (100, -100), (100, 100), (-100, 100)], self.options['lat'], self.options['lon'])
        invalid = [None, [], footprint[:3], footprint + [footprint[0]], [footprint[0]] * 4,
                   [footprint[i] for i in (0, 2, 1, 3)], [[True, 37]] * 4,
                   [[float('nan'), 37]] * 4, [[-130, 37]] * 4,
                   geographic_footprint([(-2500, -100), (2500, -100), (2500, 100), (-2500, 100)], self.options['lat'], self.options['lon'])]
        for corners in invalid:
            with self.subTest(corners=corners):
                response = self.client.post('/api/models', json=self.options | {'footprint': corners, 'res': 4})
                self.assertEqual(response.status_code, 400, response.json)
        self.submit.assert_not_called()

    def test_valid_max_size_shape_is_forwarded_to_the_generator(self):
        footprint = geographic_footprint([(-2000, -2000), (2000, -2000), (1500, 2000), (-2000, 1000)], self.options['lat'], self.options['lon'])
        response = self.client.post('/api/models', json=self.options | {'footprint': footprint, 'res': 10})
        self.assertEqual(response.status_code, 202, response.json)
        self.assertEqual(self.submit.call_args.args[2]['footprint'], footprint)

    def test_regional_footprints_require_coarse_detail_before_queueing(self):
        for detail in (1, 2, 4):
            response = self.client.post('/api/models', json=self.options | {'radius': 2000, 'res': detail})
            self.assertEqual(response.status_code, 400, response.json)
        self.submit.assert_not_called()
        response = self.client.post('/api/models', json=self.options | {'radius': 2000, 'res': 10})
        self.assertEqual(response.status_code, 202, response.json)

    def test_restart_restores_results_and_keeps_disk_retention_bounded(self):
        for index in range(26):
            job_id = f'{index:032x}'
            (web.DATA / f'{job_id}.json').write_text(json.dumps({'status':'ready'}))
            (web.DATA / f'{job_id}.stl').write_bytes(b'mesh')
        web.restore_results()
        self.assertEqual(len(web.jobs), 24)
        self.assertEqual(len(list(web.DATA.glob('*.stl'))), 24)
        self.client.post('/api/models', json=self.options)
        self.assertEqual(len(web.jobs), 24)
        self.assertEqual(len(list(web.DATA.glob('*.stl'))), 23)

    def test_reload_does_not_delete_mesh_completed_after_metadata_scan(self):
        job_id = 'b' * 32
        stl = web.DATA / f'{job_id}.stl'
        stl.write_bytes(b'mesh')
        (web.DATA / f'{job_id}.json').write_text(json.dumps({'status':'ready'}))
        # The first scan missed a model completed by the retiring worker.
        with patch.object(Path, 'glob', side_effect=[[], [stl]]):
            web.restore_results()
        self.assertTrue(stl.is_file())
        self.assertEqual(web.model_status(job_id)['status'], 'ready')

    @patch('web.generate_model')
    def test_completed_job_downloads_and_survives_in_memory_state_loss(self, generate):
        tris = heightfield_solid(np.zeros((3, 3)), 60, 2)
        generate.return_value = (tris, dict(lat=37.8052, lon=-122.2726, triangles=len(tris)))
        job_id = self.client.post('/api/models', json=self.options).json['id']
        web.run_job(job_id, self.options)
        self.assertEqual(self.client.get(f'/api/models/{job_id}').json['status'], 'ready')
        web.jobs.clear()
        with self.client.get(f'/api/models/{job_id}/model.stl') as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.mimetype, 'model/stl')
            self.assertEqual(len(response.data), 84 + 50 * len(tris))
            self.assertIn('attachment;', response.headers['Content-Disposition'])

    @patch('web.generate_model', side_effect=SystemExit('No USGS 3DEP lidar coverage at this location'))
    def test_no_coverage_is_a_visible_failure_not_process_exit(self, _generate):
        job_id = self.client.post('/api/models', json=self.options).json['id']
        web.run_job(job_id, self.options)
        result = self.client.get(f'/api/models/{job_id}').json
        self.assertEqual(result['status'], 'error')
        self.assertIn('coverage', result['message'])

    def test_unknown_model_and_path_traversal_do_not_expose_files(self):
        self.assertEqual(self.client.get('/api/models/' + 'a' * 32).status_code, 404)
        self.assertIsNone(web.model_status('../web.py'))

    @patch('web.get')
    def test_search_is_explicit_validated_and_cached(self, get):
        web.search_cache.clear()
        get.return_value.json.return_value = [{'display_name':'Oakland, California', 'lat':'37.8', 'lon':'-122.2'}]
        self.assertEqual(self.client.get('/api/search?q=x').status_code, 400)
        for _ in range(2):
            response = self.client.get('/api/search?q=Oakland')
            self.assertEqual(response.json['results'][0]['lat'], 37.8)
        get.assert_called_once()


if __name__ == '__main__':
    unittest.main()
