from unittest.mock import MagicMock, patch

from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from dcim.models import Device
from utilities.testing import create_test_device

from nbxsync.models import ZabbixConfigurationGroup, ZabbixServer, ZabbixServerAssignment
from nbxsync.systemjobs.sync_objects import SyncObjectsJob


def enqueued_jobs(queue):
    """The job data of all jobs enqueued on the mocked queue, in all batches"""
    return [job_data for call in queue.enqueue_many.call_args_list for job_data in call.args[0]]


def enqueued_instances(queue):
    return [job_data.args[0] for job_data in enqueued_jobs(queue)]


class SyncObjectsSystemJobTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.server = ZabbixServer.objects.create(name='Zabbix Server 1', url='http://zabbix1.local', token='token1')
        cls.device1 = create_test_device(name='SyncObjects Dev 1')
        cls.device2 = create_test_device(name='SyncObjects Dev 2')
        cls.device_ct = ContentType.objects.get_for_model(Device)
        cls.cfg_ct = ContentType.objects.get_for_model(ZabbixConfigurationGroup)

    @patch('nbxsync.systemjobs.sync_objects.get_queue')
    def test_run_enqueues_job_for_each_device(self, mock_get_queue):
        queue = MagicMock()
        mock_get_queue.return_value = queue

        ZabbixServerAssignment.objects.create(zabbixserver=self.server, assigned_object_type=self.device_ct, assigned_object_id=self.device1.pk)
        ZabbixServerAssignment.objects.create(zabbixserver=self.server, assigned_object_type=self.device_ct, assigned_object_id=self.device2.pk)

        job = SyncObjectsJob(job=MagicMock())
        job.run()

        instances = enqueued_instances(queue)
        self.assertEqual(len(instances), 2)
        self.assertIn(self.device1, instances)
        self.assertIn(self.device2, instances)

    @patch('nbxsync.systemjobs.sync_objects.get_queue')
    def test_run_passes_correct_args_to_create_job(self, mock_get_queue):
        queue = MagicMock()
        mock_get_queue.return_value = queue

        ZabbixServerAssignment.objects.create(zabbixserver=self.server, assigned_object_type=self.device_ct, assigned_object_id=self.device1.pk)

        job = SyncObjectsJob(job=MagicMock())
        job.run()

        (job_data,) = enqueued_jobs(queue)
        self.assertEqual(job_data.func, 'nbxsync.worker.synchost')
        self.assertEqual(job_data.timeout, 9000)
        self.assertEqual(job_data.args[0], self.device1)

    @patch('nbxsync.systemjobs.sync_objects.get_queue')
    def test_run_skips_configurationgroup_assignments(self, mock_get_queue):
        queue = MagicMock()
        mock_get_queue.return_value = queue

        cfg = ZabbixConfigurationGroup.objects.create(name='Test CFG', description='')
        ZabbixServerAssignment.objects.create(zabbixserver=self.server, assigned_object_type=self.cfg_ct, assigned_object_id=cfg.pk)

        job = SyncObjectsJob(job=MagicMock())
        job.run()

        self.assertEqual(enqueued_jobs(queue), [])

    @patch('nbxsync.systemjobs.sync_objects.get_queue')
    def test_run_stops_entirely_on_duplicate_assigned_object(self, mock_get_queue):
        queue = MagicMock()
        mock_get_queue.return_value = queue

        device3 = create_test_device(name='SyncObjects Dev 3')

        ZabbixServerAssignment.objects.create(zabbixserver=self.server, assigned_object_type=self.device_ct, assigned_object_id=self.device1.pk)
        # A second assignment for device1, to another server
        server2 = ZabbixServer.objects.create(name='Zabbix Server 2', url='http://zabbix2.local', token='token2')
        ZabbixServerAssignment.objects.create(zabbixserver=server2, assigned_object_type=self.device_ct, assigned_object_id=self.device1.pk)
        ZabbixServerAssignment.objects.create(zabbixserver=self.server, assigned_object_type=self.device_ct, assigned_object_id=device3.pk)

        job = SyncObjectsJob(job=MagicMock())
        job.run()

        # One job per device: device1 once, although it has two assignments
        instances = enqueued_instances(queue)
        self.assertEqual(len(instances), 2)
        self.assertIn(self.device1, instances)
        self.assertIn(device3, instances)

    @patch('nbxsync.systemjobs.sync_objects.get_queue')
    def test_run_does_nothing_when_no_assignments_exist(self, mock_get_queue):
        job = SyncObjectsJob(job=MagicMock())
        job.run()

        mock_get_queue.return_value.enqueue_many.assert_not_called()

    @patch('nbxsync.systemjobs.sync_objects.get_queue')
    def test_run_gets_queue_once(self, mock_get_queue):
        mock_get_queue.return_value = MagicMock()

        ZabbixServerAssignment.objects.create(zabbixserver=self.server, assigned_object_type=self.device_ct, assigned_object_id=self.device1.pk)
        ZabbixServerAssignment.objects.create(zabbixserver=self.server, assigned_object_type=self.device_ct, assigned_object_id=self.device2.pk)

        SyncObjectsJob(job=MagicMock()).run()

        mock_get_queue.assert_called_once_with('low')

    @patch('nbxsync.systemjobs.sync_objects.ENQUEUE_BATCH_SIZE', 2)
    @patch('nbxsync.systemjobs.sync_objects.get_queue')
    def test_run_enqueues_in_batches(self, mock_get_queue):
        queue = MagicMock()
        mock_get_queue.return_value = queue
        device3 = create_test_device(name='SyncObjects Dev 3')
        for device in (self.device1, self.device2, device3):
            ZabbixServerAssignment.objects.create(zabbixserver=self.server, assigned_object_type=self.device_ct, assigned_object_id=device.pk)

        SyncObjectsJob(job=MagicMock()).run()

        self.assertEqual([len(call.args[0]) for call in queue.enqueue_many.call_args_list], [2, 1])

    @patch('nbxsync.systemjobs.sync_objects.get_queue')
    def test_run_queries_do_not_grow_with_assignments(self, mock_get_queue):
        queue = MagicMock()
        mock_get_queue.return_value = queue
        cfg = ZabbixConfigurationGroup.objects.create(name='Test CFG', description='')
        ZabbixServerAssignment.objects.create(zabbixserver=self.server, assigned_object_type=self.cfg_ct, assigned_object_id=cfg.pk)
        ZabbixServerAssignment.objects.create(zabbixserver=self.server, assigned_object_type=self.device_ct, assigned_object_id=self.device1.pk)

        with CaptureQueriesContext(connection) as one:
            SyncObjectsJob(job=MagicMock()).run()

        for i in range(3):
            device = create_test_device(name=f'SyncObjects Query Dev {i}')
            ZabbixServerAssignment.objects.create(zabbixserver=self.server, assigned_object_type=self.device_ct, assigned_object_id=device.pk)

        with CaptureQueriesContext(connection) as four:
            SyncObjectsJob(job=MagicMock()).run()

        self.assertEqual(len(four), len(one))
        self.assertEqual(len(enqueued_jobs(queue)), 1 + 4)

    @patch('nbxsync.systemjobs.sync_objects.get_queue')
    def test_run_skips_missing_objects(self, mock_get_queue):
        # An assignment whose object is gone gives no job: synchost fails without an object
        queue = MagicMock()
        mock_get_queue.return_value = queue

        server2 = ZabbixServer.objects.create(name='Zabbix Server 2', url='http://zabbix2.local', token='token2')
        gone = [
            ZabbixServerAssignment.objects.create(zabbixserver=self.server, assigned_object_type=self.device_ct, assigned_object_id=self.device2.pk).pk,
            ZabbixServerAssignment.objects.create(zabbixserver=server2, assigned_object_type=self.device_ct, assigned_object_id=self.device1.pk).pk,
        ]
        ZabbixServerAssignment.objects.create(zabbixserver=self.server, assigned_object_type=self.device_ct, assigned_object_id=self.device1.pk)
        # save() validates the object, update() doesn't
        ZabbixServerAssignment.objects.filter(pk=gone[0]).update(assigned_object_id=999990)
        ZabbixServerAssignment.objects.filter(pk=gone[1]).update(assigned_object_id=999991)

        SyncObjectsJob(job=MagicMock()).run()

        self.assertEqual(enqueued_instances(queue), [self.device1])
