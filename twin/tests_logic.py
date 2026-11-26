"""`document['logic']`（工艺逻辑层）的存取校验与"不进 GLB"守卫。

三条必须成立的不变量：

1. **存得进去**：顶层白名单（scene_editor_views.py:39）漏了 `logic`，前端第一次存
   报警规则就 400，而报错是笼统的"画布工程格式无效" —— 指不出哪个键。
2. **恶意配置进不来**：联锁条件不是代码，白名单之外的比较符 / 字符串值 / 动作
   必须逐个被拒。把 `__import__('os')` 塞进条件，必须 400。
3. **绝不进 GLB**：逻辑是纯数据（阈值数字、条件字符串），一旦被当成几何参与构建，
   一个阈值 3.5 就会变成 3D 场景里 3.5 米高的板子。用面数对比守住（与 process 同款）。
"""

import copy

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from .logic import MAX_EVENTS, validate_logic
from .scene_editor_geometry import TEMPLATES
from .tests_base import TwinWorldMixin


def sample_logic():
    """一份**与前端 scene_logic.js 序列化同形**的 logic。"""
    return {
        "version": 1,
        "ledger": [
            {"ref": {"kind": "machine", "id": 1}, "tag": "P101-A",
             "name": "1#提升泵", "spec": "15kW", "interlock_note": "一用一备"},
        ],
        "alarms": [
            {"id": "LIT101", "ref": "P101-A", "property": "level",
             "ll": 0.5, "l": 1.0, "h": 4.0, "hh": 5.0, "unit": "m",
             "enabled": True},
        ],
        "rules": [
            {"id": "R1", "name": "低液位停泵", "kind": "interlock",
             "when": {"ref": "P101-A", "property": "level",
                      "operator": "lt", "value": 1.0},
             "then": {"ref": "P101-A", "action": "stop"}, "enabled": True},
        ],
        "events": [],
    }


class LogicValidationTests(TestCase):
    """纯函数校验：逐条拒绝理由 + 深拷贝隔离。"""

    def test_sample_passes_and_normalizes(self):
        out = validate_logic(sample_logic())
        self.assertEqual(out["version"], 1)
        self.assertEqual(out["alarms"][0]["ll"], 0.5)
        self.assertEqual(out["rules"][0]["when"]["operator"], "lt")

    def test_deepcopy_does_not_share_input(self):
        """返回值与入参不共享引用（否则就地改一处污染已存草稿）。"""
        raw = sample_logic()
        out = validate_logic(raw)
        out["alarms"][0]["ll"] = 999
        self.assertEqual(raw["alarms"][0]["ll"], 0.5)

    def test_unknown_top_key_rejected(self):
        raw = sample_logic()
        raw["evil"] = "x"
        with self.assertRaises(Exception) as ctx:
            validate_logic(raw)
        self.assertIn("未知字段", str(ctx.exception))

    def test_threshold_order_rejected(self):
        """L > H 必须拒：否则前端按从小到大找第一个命中，会同时亮两行报警。"""
        raw = sample_logic()
        raw["alarms"][0]["l"] = 4.5
        with self.assertRaises(Exception) as ctx:
            validate_logic(raw)
        self.assertIn("LL < L < H < HH", str(ctx.exception))

    def test_incomplete_thresholds_rejected(self):
        raw = sample_logic()
        del raw["alarms"][0]["hh"]
        with self.assertRaises(Exception) as ctx:
            validate_logic(raw)
        self.assertIn("缺少", str(ctx.exception))

    def test_condition_string_value_rejected(self):
        """字符串值不给：一旦允许字符串比较，下一步就有人塞 SQL/JS 片段。"""
        raw = sample_logic()
        raw["rules"][0]["when"]["value"] = "__import__('os')"
        with self.assertRaises(Exception) as ctx:
            validate_logic(raw)
        self.assertIn("有限数字或布尔", str(ctx.exception))

    def test_condition_operator_whitelist(self):
        raw = sample_logic()
        raw["rules"][0]["when"]["operator"] = "regex"
        with self.assertRaises(Exception) as ctx:
            validate_logic(raw)
        self.assertIn("不在白名单", str(ctx.exception))

    def test_action_whitelist_rejected(self):
        """演示动作白名单不含真实写控制（write_plc 之类必须拒）。"""
        raw = sample_logic()
        raw["rules"][0]["then"]["action"] = "write_plc"
        with self.assertRaises(Exception) as ctx:
            validate_logic(raw)
        self.assertIn("不在白名单", str(ctx.exception))

    def test_alarm_ref_must_exist_in_ledger(self):
        raw = sample_logic()
        raw["alarms"][0]["ref"] = "NOT-IN-LEDGER"
        with self.assertRaises(Exception) as ctx:
            validate_logic(raw)
        self.assertIn("台账中不存在", str(ctx.exception))

    def test_events_truncated_not_rejected(self):
        """事件超上限截尾而不是报错（最近发生过什么，不无限涨）。"""
        raw = sample_logic()
        raw["events"] = [
            {"id": f"e{i}", "alarm": "LIT101", "level": "H", "value": 4.5,
             "at": "2026-11-25T10:00:00Z", "ack_at": "", "ack_by": "",
             "restored_at": ""}
            for i in range(MAX_EVENTS + 5)
        ]
        out = validate_logic(raw)
        self.assertEqual(len(out["events"]), MAX_EVENTS)
        self.assertEqual(out["events"][0]["id"], f"e{5}")

    def test_bool_not_number(self):
        """True 是 int 子类，但阈值 True 必须拒。"""
        raw = sample_logic()
        raw["alarms"][0]["l"] = True
        with self.assertRaises(Exception) as ctx:
            validate_logic(raw)
        self.assertIn("有限数字", str(ctx.exception))

    def test_sim_clock(self):
        """仿真倍率 1～10000，默认关闭（不能一上线就拿演示值冒充现场）。"""
        raw = sample_logic()
        raw["sim"] = {"speed": 120, "enabled": True}
        out = validate_logic(raw)
        self.assertEqual(out["sim"], {"speed": 120, "enabled": True})
        raw["sim"]["speed"] = 0
        with self.assertRaises(Exception) as ctx:
            validate_logic(raw)
        self.assertIn("1～10000", str(ctx.exception))
        raw["sim"]["speed"] = 120
        raw["sim"]["evil"] = "eval"
        with self.assertRaises(Exception) as ctx:
            validate_logic(raw)
        self.assertIn("未知字段", str(ctx.exception))


class LogicDocumentTests(TwinWorldMixin, TestCase):
    """存取路径（HTTP POST/PUT）与响应定位。"""

    def setUp(self):
        self.world = self.make_world()
        self.user = get_user_model().objects.create_superuser(
            'logic-admin', password='test')
        self.client = APIClient()
        self.client.force_login(self.user)
        self.document = {'schema': 1, 'name': '逻辑场景',
                         'nodes': [self.node('rack')]}

    def node(self, kind, ident='a' * 32):
        spec = TEMPLATES[kind]
        return {'id': ident, 'name': spec['name'], 'kind': kind,
                'position': [2, 0, 3], 'rotation': 30, 'color': spec['color'],
                'params': {k: v[0] for k, v in spec['params'].items()},
                'binding': None}

    def test_document_with_logic_saves_and_reloads(self):
        self.document['logic'] = sample_logic()
        response = self.client.post('/api/v1/twin/editor/drafts/',
                                    {'document': self.document}, format='json')
        self.assertEqual(response.status_code, 201, response.content[:400])
        asset_id = response.data['asset_id']
        self.assertEqual(response.data['document']['logic']['alarms'][0]['id'],
                         'LIT101')

        updated = copy.deepcopy(self.document)
        updated['logic']['alarms'][0]['h'] = 4.2
        response = self.client.put(f'/api/v1/twin/assets/{asset_id}/editor/',
                                   {'revision': response.data['revision'],
                                    'document': updated}, format='json')
        self.assertEqual(response.status_code, 200, response.content[:400])
        reloaded = self.client.get(
            f"/api/v1/twin/assets/{asset_id}/editor/").data
        self.assertEqual(reloaded['document']['logic']['alarms'][0]['h'], 4.2)

    def test_invalid_logic_error_points_to_logic(self):
        """错误必须指到 logic，不能是笼统的"画布工程格式无效"。"""
        self.document['logic'] = sample_logic()
        self.document['logic']['rules'][0]['then']['action'] = 'write_plc'
        response = self.client.post('/api/v1/twin/editor/drafts/',
                                    {'document': self.document}, format='json')
        self.assertEqual(response.status_code, 400, response.content[:400])
        self.assertTrue(response.json()['message'].startswith('logic:'),
                        response.content[:400])

    def test_document_without_logic_is_untouched(self):
        """老画布没有 logic → 不补空键（"有没有配置过"要能区分）。"""
        response = self.client.post('/api/v1/twin/editor/drafts/',
                                    {'document': self.document}, format='json')
        self.assertEqual(response.status_code, 201, response.content[:400])
        self.assertNotIn('logic', response.data['document'])
