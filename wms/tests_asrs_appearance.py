"""库级展示外观（v1.12）的守卫。

这一组盯三件事，都是"不报错但会错"的那类：

1. **取值顺序**：库级配置必须压过已发布场景版本；两者都没有才回落默认色。
   顺序错了不会有异常，只会在现场表现为"我改了颜色但屏上没变"。
2. **结构基准**：外观按哪一版几何配的色必须能判出来。库从 13 列改到 14 列之后，
   方向与特殊位偏移仍按老几何标 —— 直接套会错位一排格子。
3. **不参与乐观锁**：只改颜色的请求不该因为参数被别人改过而 409。
   这条如果被"顺手并进 PATCH"实现，症状是"改个色一直失败"，很难归因。
"""
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from wms.models import AsrsRackConfig
from twin.asrs_component import rack_snapshot
from twin.models import (TwinAssetVersion, TwinLightweightJob, TwinModelAsset,
                         TwinScreenScene)


class RackAppearanceTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username='asrs_appearance_test', password='test-pass')
        self.client.force_login(self.user)
        self.rack = AsrsRackConfig.objects.get(library='stacker_a')
        self.url = f'/api/v1/wms/asrs/racks/{self.rack.pk}/appearance/'

    def publish_scene_style(self, color='#123456', beam='#abcdef', thickness=.12):
        """造一条旧路径：已发布到仓库大屏的场景版本带立库节点。"""
        asset = TwinModelAsset.objects.create(code='APP-TEST-SCENE', name='test')
        version = TwinAssetVersion.objects.create(
            asset=asset, version_no='v1', status='published', import_confirmed=True)
        node = {'id': 'a' * 32, 'kind': 'asrs', 'color': color,
                'params': {k: getattr(self.rack, k) for k in ('cols', 'rows', 'levels')},
                'asrs_style': {'beam_color': beam, 'beam_thickness': thickness}}
        TwinLightweightJob.objects.create(
            asset_version=version, status='succeeded',
            params={'asrs_snapshots': {node['id']: rack_snapshot(self.rack)},
                    'editor_document': {'nodes': [node]}})
        TwinScreenScene.objects.create(target='warehouse', version=version)

    def style(self):
        body = self.client.get('/api/v1/wms/asrs/canvas-style/?library=stacker_a').json()
        return body['canvas_style']

    # ---------- 取值顺序 ----------

    def test_without_appearance_falls_back_to_published_scene(self):
        self.publish_scene_style()
        value = self.style()
        self.assertEqual(value['source'], 'scene')
        self.assertEqual(value['beam_color'], '#abcdef')

    def test_rack_appearance_overrides_published_scene(self):
        self.publish_scene_style()
        resp = self.client.put(self.url, data={
            'color': '#00aa88', 'beam_color': '#ff8800', 'beam_thickness': .2,
        }, content_type='application/json')
        self.assertEqual(resp.status_code, 200)
        value = self.style()
        self.assertEqual(value['source'], 'rack')
        self.assertEqual(value['color'], '#00aa88')
        self.assertEqual(value['beam_color'], '#ff8800')
        self.assertAlmostEqual(value['beam_thickness'], .2)
        # 库级路径没有场景版本，三个标识必须为空 —— 前端据此不显示"来自 v3"
        self.assertIsNone(value['version_id'])
        self.assertIsNone(value['version_no'])
        self.assertIsNone(value['node_id'])
        self.assertFalse(value['ambiguous'])

    def test_grid_and_style_endpoint_stay_identical(self):
        """两个消费点必须逐字相同：差一个字段就是"进页面有色、轮询后变色"。"""
        self.client.put(self.url, data={'beam_color': '#ff8800'},
                        content_type='application/json')
        grid = self.client.get('/api/v1/wms/asrs/grid/?library=stacker_a&all=1').json()
        self.assertEqual(grid['library']['canvas_style'], self.style())

    def test_delete_falls_back_to_published_scene(self):
        self.publish_scene_style()
        self.client.put(self.url, data={'beam_color': '#ff8800'},
                        content_type='application/json')
        self.assertEqual(self.style()['source'], 'rack')
        self.assertEqual(self.client.delete(self.url).status_code, 200)
        self.assertEqual(self.style()['source'], 'scene')
        self.assertEqual(self.style()['beam_color'], '#abcdef')

    # ---------- 结构基准 ----------

    def test_geometry_change_marks_structure_mismatch(self):
        self.client.put(self.url, data={'beam_color': '#ff8800'},
                        content_type='application/json')
        self.assertFalse(self.style()['structure_mismatch'])
        AsrsRackConfig.objects.filter(pk=self.rack.pk).update(cols=self.rack.cols + 1)
        self.assertTrue(self.style()['structure_mismatch'])

    @override_settings(ASRS_SLOT_LAYOUT_ENABLED=True)
    def test_gap_change_marks_structure_mismatch(self):
        from wms.models import AsrsRackSlotLayout
        self.client.put(self.url, data={'beam_color': '#ff8800'},
                        content_type='application/json')
        self.assertFalse(self.style()['structure_mismatch'])
        AsrsRackSlotLayout.objects.create(rack=self.rack, excluded_slots=[[1, 1, 1, 1]])
        self.assertTrue(self.style()['structure_mismatch'])

    # ---------- 校验 ----------

    def test_invalid_values_rejected_not_silently_dropped(self):
        for payload in (
            {'beam_color': 'red'},
            {'color': '#12345'},
            {'beam_thickness': .5},
            {'beam_thickness': 0.01},
            {'asrs_layout': {'column_reverse': 'yes', 'row_reverse': False,
                             'depth_reverse': False, 'offsets': {}}},
            {'asrs_layout': {'column_reverse': False, 'row_reverse': False,
                             'depth_reverse': False,
                             'offsets': {'1,1,1,1': [11, 0, 0]}}},
        ):
            resp = self.client.put(self.url, data=payload, content_type='application/json')
            self.assertEqual(resp.status_code, 400, f'{payload} 应被拒绝')

    def test_empty_put_is_rejected(self):
        """空 PUT 不许静默成功：否则"点保存但什么都没变"会变成常态。"""
        self.assertEqual(
            self.client.put(self.url, data={}, content_type='application/json').status_code, 400)

    def test_write_requires_permission(self):
        plain = get_user_model().objects.create_user(
            username='asrs_appearance_viewer', password='test-pass')
        self.client.force_login(plain)
        resp = self.client.put(self.url, data={'beam_color': '#ff8800'},
                               content_type='application/json')
        self.assertIn(resp.status_code, (403, 401))
        # 读不受影响：只读的人也要能看见颜色
        self.assertEqual(self.client.get(self.url).status_code, 200)


class AsrsGridSummaryTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username='asrs_summary_test', password='test-pass')
        self.client.force_login(self.user)

    def test_summary_returns_stats_without_cells(self):
        resp = self.client.get('/api/v1/wms/asrs/grid/?library=stacker_a&summary=1')
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertIn('stats', body)
        self.assertIn('library', body)
        self.assertNotIn('layers', body)
        self.assertNotIn('cells', body)
        # 与 all=1 的合计必须相等：两套算法会在"占用率"上分叉
        full = self.client.get('/api/v1/wms/asrs/grid/?library=stacker_a&all=1').json()
        self.assertEqual(body['stats'], full['stats'])

    def test_summary_library_contains_revision_and_style(self):
        body = self.client.get('/api/v1/wms/asrs/grid/?library=stacker_a&summary=1').json()
        for key in ('cols', 'rows', 'depths', 'levels', 'rack_revision', 'canvas_style'):
            self.assertIn(key, body['library'])


class AppearanceContractGuardTests(TestCase):
    """契约点了名却没人守 = 下一个人会照旧路径改（AGENTS.md 契约唯一来源）。"""

    def test_contract_mentions_every_new_field(self):
        contract = open('docs/asrs_component.md', encoding='utf-8').read()
        for token in ('appearance', 'source', 'summary=1', 'preview=1',
                      'AsrsRackAppearance', 'structure_mismatch', 'geometry',
                      'excluded_slots'):
            self.assertTrue(token in contract,
                            f'立库展示契约缺少 {token}（doc/asrs_component.md）')


class NewRackPreviewChainTests(TestCase):
    """新建一座库 → 两个仓库视图能预览 → 外观能存（端到端，无浏览器）。

    这一组盯的是**新库的第一屏**：新库有参数、零库位，两页会满屏"未建档"。
    服务端必须保证：summary 能算、all=1 不报错、外观能写、取值顺序对。
    少一条，用户建完库点「去预览」就是一个 500 或一片空白。
    """

    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username='asrs_new_rack_test', password='test-pass')
        self.client.force_login(self.user)
        self.src = AsrsRackConfig.objects.get(library='stacker_a')

    def create_rack(self, code='rack_test_x'):
        payload = {
            'name': '测试库 X', 'library': code, 'zone': 'X', 'short': 'X',
            'kind': self.src.kind, 'type_code': self.src.type_code or self.src.kind,
            'cols': 6, 'rows': 2, 'depths': 1, 'levels': 3, 'aisles': 1,
            'w': 9.0, 'd': 4.0, 'h': 12.0,
            'rack_depth_mm': 2400, 'aisle_width_mm': 1500,
        }
        resp = self.client.post('/api/v1/wms/asrs/racks/', data=payload,
                                content_type='application/json')
        self.assertEqual(resp.status_code, 201, resp.content[:200])
        return resp.json()['data']

    def test_new_rack_preview_chain(self):
        rack = self.create_rack()
        code = rack['library']
        self.assertEqual(rack['slot_count'], 6 * 2 * 1 * 3)
        self.assertEqual(rack['location_count'], 0)
        self.assertEqual(rack['diff'], rack['slot_count'])

        # ① 摘要：新库零库位也能算，且整库统计 = 规则格口数（全部未建档）
        summary = self.client.get(
            f'/api/v1/wms/asrs/grid/?library={code}&summary=1')
        self.assertEqual(summary.status_code, 200)
        body = summary.json()
        self.assertEqual(body['stats']['total'], rack['slot_count'])
        self.assertEqual(body['stats']['unregistered'], rack['slot_count'])
        self.assertEqual(body['stats']['used'], 0)

        # ② 外观：没有库配置、也没有发布场景 → null（视图回落默认色，不报错）
        self.assertIsNone(body['library']['canvas_style'])

        # ③ 存外观 → 取值顺序立刻切到库配置
        put = self.client.put(
            f'/api/v1/wms/asrs/racks/{rack["id"]}/appearance/',
            data={'color': '#00aa88', 'beam_color': '#ff8800', 'beam_thickness': .1},
            content_type='application/json')
        self.assertEqual(put.status_code, 200, put.content[:200])
        style = self.client.get(
            f'/api/v1/wms/asrs/canvas-style/?library={code}').json()['canvas_style']
        self.assertEqual(style['source'], 'rack')
        self.assertEqual(style['beam_color'], '#ff8800')
        self.assertFalse(style['structure_mismatch'])

        # ④ 全量格口仍能读出（预览页 ?preview=1 就是这条路径）
        grid = self.client.get(f'/api/v1/wms/asrs/grid/?library={code}&all=1')
        self.assertEqual(grid.status_code, 200)
        self.assertEqual(grid.json()['library']['canvas_style']['color'], '#00aa88')

        # ⑤ 改几何 → 外观自己报"需重新保存"（不是静默按老几何画）
        patched = self.client.patch(
            f'/api/v1/wms/asrs/racks/{rack["id"]}/',
            data={'revision': rack['revision'], 'cols': 7},
            content_type='application/json')
        self.assertEqual(patched.status_code, 200, patched.content[:200])
        after = self.client.get(
            f'/api/v1/wms/asrs/canvas-style/?library={code}').json()['canvas_style']
        self.assertTrue(after['structure_mismatch'])


class RackZoneTests(TestCase):
    """库区划分（v1.13）：按列分段，纯展示。

    盯三件不会报错的事：越界、重叠、颜色不合法。
    重叠尤其阴 —— 两段压在一起只看得见一个颜色，用户会以为"我设的 5 个区丢了 1 个"。
    """

    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username='asrs_zone_test', password='test-pass')
        self.client.force_login(self.user)
        self.rack = AsrsRackConfig.objects.get(library='stacker_a')
        self.url = f'/api/v1/wms/asrs/racks/{self.rack.pk}/appearance/'

    def put(self, zones):
        return self.client.put(self.url, data={'zones': zones},
                               content_type='application/json')

    def test_valid_zones_reach_both_consumers(self):
        zones = [{'name': 'A区', 'color': '#3b82f6', 'from_col': 1, 'to_col': 6},
                 {'name': 'B区', 'color': '#22c55e', 'from_col': 8, 'to_col': 13}]
        self.assertEqual(self.put(zones).status_code, 200)
        style = self.client.get('/api/v1/wms/asrs/canvas-style/?library=stacker_a').json()['canvas_style']
        self.assertEqual([z['name'] for z in style['zones']], ['A区', 'B区'])
        # 网格响应里的同一字段必须与 canvas-style 端点逐字相同
        grid = self.client.get('/api/v1/wms/asrs/grid/?library=stacker_a&summary=1').json()
        self.assertEqual(grid['library']['canvas_style']['zones'], style['zones'])

    def test_overlap_rejected_with_readable_reason(self):
        resp = self.put([{'name': 'A区', 'color': '#3b82f6', 'from_col': 1, 'to_col': 6},
                         {'name': 'B区', 'color': '#22c55e', 'from_col': 6, 'to_col': 9}])
        self.assertEqual(resp.status_code, 400)
        message = resp.json().get('message', '')
        self.assertIn('重叠', message)
        self.assertIn('A区', message)   # 指出是哪两段，别只说"不合法"

    def test_out_of_range_and_bad_color_and_too_many(self):
        cases = [
            [{'name': 'X', 'color': '#3b82f6', 'from_col': 1, 'to_col': self.rack.cols + 1}],
            [{'name': 'X', 'color': 'blue', 'from_col': 1, 'to_col': 2}],
            [{'name': '', 'color': '#3b82f6', 'from_col': 1, 'to_col': 2}],
            [{'name': 'X', 'color': '#3b82f6', 'from_col': 5, 'to_col': 2}],
            [{'name': f'Z{i}', 'color': '#3b82f6', 'from_col': 1, 'to_col': 1} for i in range(13)],
        ]
        for zones in cases:
            self.assertEqual(self.put(zones).status_code, 400, f'{zones} 应被拒绝')

    def test_empty_list_clears_zones(self):
        self.put([{'name': 'A区', 'color': '#3b82f6', 'from_col': 1, 'to_col': 6}])
        self.assertEqual(self.put([]).status_code, 200)
        style = self.client.get('/api/v1/wms/asrs/canvas-style/?library=stacker_a').json()['canvas_style']
        self.assertEqual(style['zones'], [])


class RackRenderDimsTests(TestCase):
    """格口米制比例（v1.13）：2D 格子长宽比与 3D 体块比例的**唯一来源**。"""

    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username='asrs_dims_test', password='test-pass')
        self.client.force_login(self.user)
        self.rack = AsrsRackConfig.objects.get(library='stacker_a')

    def test_library_carries_metre_dimensions(self):
        library = self.client.get(
            '/api/v1/wms/asrs/grid/?library=stacker_a&summary=1').json()['library']
        for key in ('bay_width', 'row_depth', 'layer_height', 'aisle_width'):
            self.assertIn(key, library)
            self.assertGreater(library[key], 0)
        # 派生口径：库房宽 ÷ 列数、单排进深
        self.assertAlmostEqual(library['bay_width'], round(self.rack.w_mm / 1000 / self.rack.cols, 3), places=3)
        self.assertAlmostEqual(library['row_depth'], round(self.rack.rack_depth_mm / 1000, 3), places=3)
        self.assertAlmostEqual(library['layer_height'], round(self.rack.h_mm / 1000 / self.rack.levels, 3), places=3)

    def test_change_params_moves_dims(self):
        """改库房高，层距必须跟着变 —— 否则 3D 对参数完全免疫（本轮修的就是这个）。"""
        before = self.client.get(
            '/api/v1/wms/asrs/grid/?library=stacker_a&summary=1').json()['library']['layer_height']
        self.client.patch(f'/api/v1/wms/asrs/racks/{self.rack.pk}/',
                          data={'revision': self.rack.revision, 'h': round(self.rack.h_mm / 1000 + 5, 1)},
                          content_type='application/json')
        after = self.client.get(
            '/api/v1/wms/asrs/grid/?library=stacker_a&summary=1').json()['library']['layer_height']
        self.assertGreater(after, before)


class RackPermissionSplitTests(TestCase):
    """新增与编辑是**两项权限**（2026-11-12 用户要求）。

    盯的是"给了 change 却没给 add"这类真实场景：按钮必须消失、接口必须 403，
    而且 403 的文案要指向**另一个**权限名 —— 否则用户拿着 change 去申请，永远点不出来。
    """

    def setUp(self):
        from django.contrib.auth.models import Permission
        from django.contrib.contenttypes.models import ContentType
        self.ctype = ContentType.objects.get_for_model(AsrsRackConfig)
        self.rack = AsrsRackConfig.objects.get(library='stacker_a')

    def make_user(self, codenames):
        from django.contrib.auth.models import Permission
        user = get_user_model().objects.create_user(
            username='perm_' + '_'.join(codenames or ['none']), password='test-pass')
        user.is_staff = True
        for code in codenames:
            user.user_permissions.add(Permission.objects.get(content_type=self.ctype, codename=code))
        return user

    def payload(self, code):
        return {'name': '权限测试库', 'library': code, 'zone': 'Q', 'short': 'Q',
                'kind': self.rack.kind, 'type_code': self.rack.type_code or self.rack.kind,
                'cols': 4, 'rows': 2, 'depths': 1, 'levels': 2, 'aisles': 1,
                'w': 6.0, 'd': 3.0, 'h': 8.0}

    def test_change_without_add_cannot_create(self):
        user = self.make_user(['view_asrsrackconfig', 'change_asrsrackconfig'])
        self.client.force_login(user)
        rows = self.client.get('/api/v1/wms/asrs/racks/').json()['data']
        self.assertTrue(rows[0]['can_edit'], '有 change：can_edit 应为真')
        self.assertFalse(rows[0]['can_add'], '没有 add：can_add 必须为假（按钮要消失）')
        resp = self.client.post('/api/v1/wms/asrs/racks/', data=self.payload('perm_x1'),
                                content_type='application/json')
        self.assertEqual(resp.status_code, 403)
        self.assertIn('add_asrsrackconfig', resp.json().get('message', ''))

    def test_add_without_change_cannot_edit(self):
        user = self.make_user(['view_asrsrackconfig', 'add_asrsrackconfig'])
        self.client.force_login(user)
        rows = self.client.get('/api/v1/wms/asrs/racks/').json()['data']
        self.assertTrue(rows[0]['can_add'], '有 add：can_add 应为真')
        self.assertFalse(rows[0]['can_edit'], '没有 change：can_edit 必须为假')
        resp = self.client.patch(f'/api/v1/wms/asrs/racks/{self.rack.pk}/',
                                 data={'revision': self.rack.revision, 'cols': 12},
                                 content_type='application/json')
        self.assertEqual(resp.status_code, 403)
        # 但新增是允许的
        created = self.client.post('/api/v1/wms/asrs/racks/', data=self.payload('perm_x2'),
                                   content_type='application/json')
        self.assertEqual(created.status_code, 201)
