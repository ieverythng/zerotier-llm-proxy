"""Private portable catalog revisions; opening, editing and saving never touch a backend."""
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import tempfile

from .civilian_profiles import CATALOG, digest, preview, read_catalog, resolved_thresholds, token


def revise(catalog, profile_id, preset_id, *, repository=None, default=None, preferences=None, variant=None):
    """Change one profile. Tuning a shared preset creates a new member, never mutates its source."""
    preview(catalog, profile_id, preset_id, repository=repository)
    result = deepcopy(catalog)
    profile = next(p for p in result['profiles'] if p['profile_id'] == profile_id)
    if variant is not None:
        name, context, cap = variant
        token(name)
        presets = {p['preset_id']:p for p in result['presets']}
        if name in presets:
            raise ValueError('A variant needs a new, unused preset ID.')
        result['presets'].append({**deepcopy(presets[preset_id]), 'preset_id':name, 'title':name,
                                  'context_positions':context,'output_ceiling':cap})
        profile['preset_ids'].append(name)
    if preferences is not None:
        profile['preferences'] = deepcopy(preferences)
    if default is not None:
        profile['default_preset_id'] = default
    preview(result,profile_id,repository=repository)
    return result


def edit_dialog(deck, store, ask=input, tell=print):
    """Edit one draft in cooked terminal mode. Only literal SAVE publishes it."""
    profile = deck.profile
    pid, member = profile['profile_id'], deck.selection['preset_id']
    prefs = deepcopy(profile['preferences'])
    options = {}
    def field(label, current):
        answer = ask(f'{label} [{current}] > ').strip()
        return answer or current
    tell(f"{pid} · selected {member} · default {profile['default_preset_id']}")
    action = ask('1 Make selected default · 2 Priorities and targets · 3 New context/output variant · Enter cancel > ').strip()
    if action == '1':
        options['default'] = member
    elif action == '2':
        order = field('Priority order (comma-separated)',','.join(prefs['priority_order']))
        prefs['priority_order'] = [word.strip() for word in order.split(',')]
        if sorted(prefs['priority_order']) != sorted(prefs['criteria']):
            raise ValueError('List each known criterion exactly once.')
        for metric in prefs['priority_order']:
            prefs['criteria'][metric] = field(metric+' require/prefer/ignore',prefs['criteria'][metric])
        limits = resolved_thresholds(prefs)
        for name, old in limits.items():
            value = field(name, 'none' if old is None else str(old))
            limits[name] = (None if value=='none' else int(value)) if name=='minimum_input_tokens' else float(value)
        prefs['thresholds'] = limits
        options['preferences'] = prefs
    elif action == '3':
        cfg = deck.selection['requested_configuration']
        name = ask('New preset ID > ').strip()
        context = int(field('Context positions',str(cfg['context_positions'])))
        cap = int(field('Output ceiling',str(cfg['output_ceiling'])))
        options['variant'] = name,context,cap
        if ask('Make this variant the profile default? [y/N] > ').strip().lower() == 'y':
            options['default'] = name
    else:
        return None
    draft = revise(deck.catalog,pid,member,repository=deck.repository,**options)
    if draft == deck.catalog:
        tell('No change.'); return None
    chosen = options['variant'][0] if 'variant' in options else member
    proposed = preview(draft,pid,chosen,repository=deck.repository)
    new_profile = next(p for p in draft['profiles'] if p['profile_id']==pid)
    tell(f"Default: {new_profile['default_preset_id']} · selected: {chosen} · "
         f"{proposed['requested_configuration']['context_positions']:,} positions / {proposed['requested_configuration']['output_ceiling']:,} output ceiling")
    tell(json.dumps(new_profile['preferences'],ensure_ascii=False))
    if ask('Type SAVE to publish this personal revision (does not start a model) > ').strip() != 'SAVE':
        return None
    path = store.save(deck.catalog_path,deck.catalog,draft,profile=pid,repository=deck.repository)
    return path, draft, chosen


class PersonalCatalog:
    @classmethod
    def for_runtime(cls, runtime_root):
        return cls(Path(runtime_root)/'.runtime/civilian-watson/personal-catalog')

    def __init__(self, directory, seed=CATALOG):
        self.directory = Path(directory)
        self.seed = Path(seed).resolve()

    def latest(self):
        # Only complete numeric revision names participate. Readers never create state.
        paths = (p for p in self.directory.glob('*.json') if re.fullmatch(r'[0-9]{8}\.json',p.name))
        return max(paths,default=self.seed,key=lambda path:path.name)

    def save(self, base_path, base, candidate, *, profile, repository=None):
        preview(candidate,profile,repository=repository)
        current = self.latest()
        if current.resolve() != Path(base_path).resolve() or digest('catalog',read_catalog(current)) != digest('catalog',base):
            raise ValueError('Catalog changed in another editor. Reopen -Personal; no settings saved.')
        if candidate == base:
            return current
        revision = 1 if current == self.seed else int(current.stem)+1
        if revision > 99999999:
            raise ValueError('Personal revision limit reached.')
        data = (json.dumps(candidate,ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode('utf-8')
        if len(data)>1024**2:
            raise ValueError('Catalog exceeds the portable size limit.')
        self.directory.mkdir(parents=True,exist_ok=True)
        target = self.directory / f'{revision:08}.json'
        fd, scratch = tempfile.mkstemp(dir=self.directory,prefix='.editing-')
        try:
            with os.fdopen(fd,'wb') as stream:
                stream.write(data); stream.flush(); os.fsync(stream.fileno())
            try:
                os.link(scratch,target)  # Atomic, exclusive publish. Never replace a competing save.
            except FileExistsError as exc:
                raise ValueError('Another editor saved first. Reopen -Personal; no settings saved.') from exc
        finally:
            Path(scratch).unlink(missing_ok=True)
        return target.resolve()
