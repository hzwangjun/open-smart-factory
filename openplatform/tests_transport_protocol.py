from django.test import SimpleTestCase
from openplatform.transport_protocol import (TransportProtocolError, build_rcs_submit,
    parse_rcs_feedback, parse_generic_feedback)

class TransportProtocolTests(SimpleTestCase):
    def test_rcs_task_preserves_pickup_delivery_and_external_id(self):
        body = build_rcs_submit(task_no='WT-001', source='A', destination='B')
        self.assertEqual(body['robotTaskCode'], 'WT-001')
        self.assertEqual([(r['code'], r['operation']) for r in body['targetRoute']],
                         [('A', 'COLLECT'), ('B', 'DELIVERY')])

    def test_rcs_intermediate_and_wrong_completion_are_not_arrival(self):
        payload = {'robotTaskCode':'WT-001', 'singleRobotCode':'AGV-1',
                   'values':{'method':'outbin', 'slotCode':'A'}}
        kwargs = {'expected_task':'WT-001', 'expected_robot':'AGV-1', 'expected_destination':'B'}
        self.assertEqual(parse_rcs_feedback(payload, **kwargs)['phase'], 'in_transit')
        payload['values']['method'] = 'end'
        with self.assertRaisesRegex(TransportProtocolError, '目标不一致'):
            parse_rcs_feedback(payload, **kwargs)
        payload['values']['slotCode'] = 'B'
        self.assertEqual(parse_rcs_feedback(payload, **kwargs)['phase'], 'arrived')
        payload['singleRobotCode'] = 'AGV-2'
        with self.assertRaises(TransportProtocolError):
            parse_rcs_feedback(payload, **kwargs)

    def test_configured_generic_paths_reject_unknown_states_and_scripts(self):
        mapping={'task':'job.id','robot':'job.robot','event':'job.state','station':'job.site'}
        payload={'job':{'id':'WT-001','robot':'R1','state':'COMPLETE','site':'B'}}
        args={'mapping':mapping,'states':{'COMPLETE':'arrived'},'expected_task':'WT-001',
              'expected_robot':'R1','expected_destination':'B'}
        self.assertEqual(parse_generic_feedback(payload, **args)['phase'], 'arrived')
        payload['job']['state'] = 'UNKNOWN'
        with self.assertRaises(TransportProtocolError): parse_generic_feedback(payload, **args)
        args['mapping'] = {**mapping,'task':'job.__class__()'}
        with self.assertRaises(TransportProtocolError): parse_generic_feedback(payload, **args)
