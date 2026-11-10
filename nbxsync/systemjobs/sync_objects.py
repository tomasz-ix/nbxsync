from django.contrib.contenttypes.models import ContentType
from django_rq import get_queue
from rq import Queue

from netbox.jobs import JobRunner, system_job

from nbxsync.models import ZabbixServerAssignment, ZabbixConfigurationGroup
from nbxsync.settings import get_plugin_settings

# Jobs per Redis transaction: Redis serves no other client while it runs one
ENQUEUE_BATCH_SIZE = 1000


def GetSyncInterval():
    pluginsettings = get_plugin_settings()
    return pluginsettings.backgroundsync.objects.interval


@system_job(interval=GetSyncInterval())
class SyncObjectsJob(JobRunner):
    class Meta:
        name = 'Zabbix Sync Hosts job'

    def run(self, *args, **kwargs):
        # dont try to sync ZabbixConfigurationGroups
        configgroup_type = ContentType.objects.get_for_model(ZabbixConfigurationGroup)
        # One assignment per object: an object can be assigned to more than one Zabbix server
        assignments = ZabbixServerAssignment.objects.exclude(assigned_object_type=configgroup_type).order_by('assigned_object_type', 'assigned_object_id').distinct('assigned_object_type', 'assigned_object_id').prefetch_related('assigned_object')

        job_datas = [
            Queue.prepare_data('nbxsync.worker.synchost', args=[obj.assigned_object], timeout=9000)
            for obj in assignments
            # The assigned object can be gone: synchost fails without one
            if obj.assigned_object is not None
        ]

        queue = get_queue('low')
        for start in range(0, len(job_datas), ENQUEUE_BATCH_SIZE):
            queue.enqueue_many(job_datas[start : start + ENQUEUE_BATCH_SIZE])
