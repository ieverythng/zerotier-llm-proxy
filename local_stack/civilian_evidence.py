"""Local-only, immutable trial receipts. Does not grant startup authority or store prompt text."""
import hashlib
import json
import re
from datetime import datetime
import os
import tempfile
from pathlib import Path

from .civilian_measure import EXPECTED, QUESTION, WORKLOAD
from local_stack.civilian_profiles import deployment_key, digest, fields, number, observation, read_json


_TRIAL_FIELDS = ('workload_id','actual_input','actual_output','correct','min_ram_mib','min_vram_mib',
                 'prefill_tps','decode_tps','first_token_s','stop_reason')


def _check_image_deployment(deployment, source):
    if source.get('schema_version') == 'watson.native_image_source/v1':
        settings = deployment['effective_settings']
        if ('vision' not in deployment['artifact_hashes'] or settings.get('vision_placement') != 'cpu' or
                settings.get('info.images') != '1'):
            raise ValueError('Image receipt lacks the CPU vision artifact or effective settings.')


def native_trial(selection, source):
    from .civilian_onboarding import DEPTH_WORKLOAD, fixture
    version = source.get('schema_version')
    depth_trial = version == 'watson.native_depth_source/v1'
    image_trial = version == 'watson.native_image_source/v1'
    expected_fields = ('planned_depth','fixture_words') if depth_trial else ()
    if image_trial:
        expected_fields = ('pair_id','image_case','image_sha256','template_input','image_expansion')
    fields(source, (*expected_fields, *_TRIAL_FIELDS, 'schema_version','invocation_id','instance_id','started_at','ended_at',
                    'configuration_id','deployment_key','input_kind','prompt_sha256','expected_sha256','answer_sha256',
                    'requested_output','fresh_input','reused_input','memory_scope','guard_samples','prefill_ms','decode_ms','wall_s'))
    question, answer, workload, kind = QUESTION, EXPECTED, WORKLOAD, 'text'
    if image_trial:
        from .civilian_vision import IMAGE_WORKLOAD, image_probe
        tray = image_probe(source['image_case'],source['pair_id'])
        question, answer, workload, kind = tray.text, tray.expected, IMAGE_WORKLOAD, 'image_text'
        size = number(source['template_input'],1,source['actual_input']-1,integer=True)
        expansion = number(source['image_expansion'],1,source['actual_input']-1,integer=True)
        if (selection['requested_configuration']['vision_mode'] != 'cpu' or tray.image_sha256 != source['image_sha256'] or
                size + expansion != source['actual_input']):
            raise ValueError('Image bytes, placement or expanded input count does not match the tray fixture.')
    if depth_trial:
        workload = DEPTH_WORKLOAD
        probe = fixture(source['planned_depth'],source['fixture_words'])
        question, answer = probe.text, probe.expected
        if (selection['requested_configuration']['vision_mode'] != 'off' or
                probe.depth + source['requested_output'] + 32 > selection['requested_configuration']['context_positions']):
            raise ValueError('Depth trial does not fit the fixture contract.')
    if (selection['requested_configuration']['backend_kind'] != 'strata-native'
            or selection['requested_configuration']['registered_model_ref'] != 'stock-qwen4-compact'
            or (not depth_trial and not image_trial and version != 'watson.native_text_source/v1') or source['input_kind'] != kind
            or source['memory_scope'] != 'session_start_through_trial_end' or source['workload_id'] != workload
            or source['prompt_sha256'] != hashlib.sha256(question.encode()).hexdigest()
            or source['expected_sha256'] != hashlib.sha256(answer.encode()).hexdigest()
            or source['configuration_id'] != selection['configuration_id'] or source['deployment_key'] != selection['deployment_key']
            or source['requested_output'] != selection['requested_configuration']['output_ceiling']):
        raise ValueError('Native trial bindings do not match the confirmed measurement.')
    for key in ('prompt_sha256','expected_sha256','answer_sha256','invocation_id','instance_id'):
        length = 32 if key.endswith('_id') else 64
        if not isinstance(source[key],str) or not re.fullmatch('[0-9a-f]{%d}' % length,source[key]):
            raise ValueError('Invalid native source identifier.')
    dates = [datetime.fromisoformat(source[key]) for key in ('started_at','ended_at')]
    if any(d.tzinfo is None for d in dates) or dates[1] < dates[0]:
        raise ValueError('Invalid invocation interval.')
    total = source['actual_input']
    fresh = number(source['fresh_input'],0,total,integer=True)
    reused = number(source['reused_input'],0,total,integer=True)
    number(source['guard_samples'],1,10**9,integer=True)
    for key in ('prefill_ms','decode_ms','wall_s'):
        number(source[key],0,1e12)
    if (fresh + reused != total or source['correct'] is not (source['expected_sha256'] == source['answer_sha256'])
            or total + source['requested_output'] > selection['requested_configuration']['context_positions']):
        raise ValueError('Inconsistent trial counts or verdict.')
    encoded = json.dumps(source,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
    return {**{k:source[k] for k in _TRIAL_FIELDS}, 'source_sha256':hashlib.sha256(encoded).hexdigest()}


class EvidenceStore:
    def __init__(self, directory):
        self.directory = Path(directory)

    def record_native(self, selection, deployment, source):
        _check_image_deployment(deployment,source)
        return self._record(selection, deployment, native_trial(selection, source), source)

    def record(self, selection, deployment, **trial):
        return self._record(selection, deployment, trial, None)

    def _record(self, selection, deployment, trial, source):
        cfg = selection['requested_configuration']
        cid = digest('configuration', cfg)
        if cid != selection['configuration_id'] or deployment_key(cid, deployment) != selection['deployment_key']:
            raise ValueError('selection does not match the observed deployment')
        measured = observation(selection, **trial)
        receipt = {'schema_version': 'watson.trial_receipt/v1', 'configuration': cfg,
                   'deployment': deployment, 'observation': measured}
        if source is not None:
            receipt.update(schema_version='watson.native_trial_receipt/v1', source=source)
        slug = digest('trial-receipt', receipt).rsplit(':', 1)[1]
        folder = self.directory / measured['deployment_key'].rsplit(':', 1)[1]
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / (slug + '.json')
        fd, scratch = tempfile.mkstemp(dir=folder, suffix='.partial')
        try:
            with os.fdopen(fd, 'w', encoding='utf8') as stream:
                json.dump(receipt, stream, sort_keys=True, allow_nan=False)
                stream.flush(); os.fsync(stream.fileno())
            try:
                os.link(scratch, target)  # Publish a complete file, never replace one.
            except FileExistsError:
                if read_json(target) != receipt:
                    raise ValueError('conflicting stored receipt')
        finally:
            Path(scratch).unlink(missing_ok=True)
        return target

    def history(self, selection, deployment):
        cid = digest('configuration', selection['requested_configuration'])
        key = deployment_key(cid, deployment)
        if cid != selection['configuration_id'] or key != selection['deployment_key']:
            raise ValueError('selection does not match this host/runtime')
        return [self._verified(selection, path, read_json(path)) for path in
                sorted((self.directory / key.rsplit(':', 1)[1]).glob('*.json'))]

    @staticmethod
    def _verified(selection, path, record):
        native = record['schema_version'] == 'watson.native_trial_receipt/v1'
        fields(record, ('schema_version','configuration','deployment','observation') + (('source',) if native else ()))
        key = deployment_key(selection['configuration_id'],record['deployment'])
        if ((not native and record['schema_version'] != 'watson.trial_receipt/v1')
                or record['configuration'] != selection['requested_configuration'] or key != selection['deployment_key']
                or path.parent.name != key.rsplit(':',1)[1] or path.stem != digest('trial-receipt',record).rsplit(':',1)[1]):
            raise ValueError('Receipt identity or configuration mismatch.')
        stored = record['observation']
        data = {k:v for k,v in stored.items() if k not in ('observation_id','schema_version','deployment_key')}
        if native:
            _check_image_deployment(record['deployment'],record['source'])
            if native_trial(selection,record['source']) != data:
                raise ValueError('Native observation does not match its stored source.')
        if observation(selection, **data) != stored:
            raise ValueError('Invalid trial observation.')
        return stored

    def recent_native(self, selection, limit=3):
        """Historical display across deployments; never determine the current host's fit."""
        import heapq
        number(limit,1,16,integer=True)
        return heapq.nlargest(limit,self.native_rows(selection),key=lambda r:datetime.fromisoformat(r['source']['ended_at']))

    def native_rows(self, selection):
        """All verified sources for this configuration, not just the latest display rows."""
        for path in self.directory.glob('*/*.json'):
            record = read_json(path)
            if record.get('schema_version') != 'watson.native_trial_receipt/v1' or record.get('configuration') != selection['requested_configuration']:
                continue
            deployment = record['deployment']
            key = deployment_key(selection['configuration_id'],deployment)
            obs = self._verified({**selection,'deployment_key':key},path,record)
            yield dict(observation=obs,source=record['source'],deployment=deployment)
