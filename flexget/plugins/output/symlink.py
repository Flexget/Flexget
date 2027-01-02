import os
from pathlib import Path

from loguru import logger

from flexget import plugin
from flexget.event import event
from flexget.utils.pathscrub import pathscrub
from flexget.utils.template import RenderError

logger = logger.bind(name='symlink')


class Symlink:
    schema = {
        'oneOf': [
            {
                'title': 'specify options',
                'type': 'object',
                'properties': {
                    'to': {'type': 'string', 'format': 'path'},
                    'rename': {'type': 'string'},
                    'existing': {'type': 'string', 'enum': ['ignore', 'fail']},
                    'link_type': {'type': 'string', 'enum': ['soft', 'hard']},
                },
                'required': ['to'],
                'additionalProperties': False,
            },
            {'title': 'specify path', 'type': 'string', 'format': 'path'},
        ]
    }

    def prepare_config(self, config):
        if not isinstance(config, dict):
            config = {'to': config}

        config.setdefault('existing', 'fail')
        config.setdefault('link_type', 'soft')

        return config

    @plugin.priority(0)
    def on_task_output(self, task, config):
        if not config:
            return
        config = self.prepare_config(config)
        existing = config['existing']
        for entry in task.accepted:
            if 'location' not in entry:
                entry.fail('Does not have location field for symlinking')
                continue
            linkfrom = Path(entry['location'])
            linkfrom_name = linkfrom.name

            # get the proper path and name in order of: entry, config, above split
            linkto_path = entry.get('link_to', config.get('to', str(linkfrom.parent)))
            if config.get('rename'):
                linkto_name = config['rename']
            elif entry.get('filename') and entry['filename'] != linkfrom_name:
                # entry specifies different filename than what was split from the path
                # since some inputs fill in filename it must be different in order to be used
                linkto_name = entry['filename']
            else:
                linkto_name = linkfrom_name

            try:
                linkto_path = entry.render(linkto_path)
            except RenderError as err:
                raise plugin.PluginError(
                    f'Path value replacement `{linkto_path}` failed: {err.args[0]}'
                )
            try:
                if config.get('rename'):
                    linkto_name = entry.render(linkto_name)
            except RenderError as err:
                raise plugin.PluginError(
                    f'Filename value replacement `{linkto_name}` failed: {err.args[0]}'
                )

            # Clean invalid characters with pathscrub plugin
            linkto_path = Path(pathscrub(str(Path(linkto_path).expanduser())))
            linkto_name = pathscrub(linkto_name, filename=True)

            # Join path and filename
            linkto = linkto_path / linkto_name
            if linkto == linkfrom:
                raise plugin.PluginWarning('source and destination are the same.')

            # Hardlinks for dirs will not be failed here
            if linkto.exists() and (config['link_type'] == 'soft' or linkfrom.is_file()):
                msg = f'Symlink destination {linkto} already exists'
                if existing == 'ignore':
                    logger.verbose(msg)
                else:
                    entry.fail(msg)
                continue
            logger.verbose('{}link `{}` to `{}`', config['link_type'], linkfrom, linkto)
            try:
                if config['link_type'] == 'soft':
                    linkto.symlink_to(linkfrom)
                elif linkfrom.is_dir():
                    self.hard_link_dir(linkfrom, linkto, existing)
                else:
                    linkto.parent.mkdir(parents=True, exist_ok=True)
                    linkto.hardlink_to(linkfrom)
            except OSError as e:
                entry.fail('Failed to create {}link, {}'.format(config['link_type'], e))

    def hard_link_dir(self, path, destination, existing):
        if not destination.exists():
            try:
                destination.mkdir(parents=True)
            except OSError as e:
                # Raised when it already exists, but are there other cases?
                logger.debug('Failed to create destination dir {}: {}', destination, e)
        # 'recursively' traverse and hard link
        working_dir = Path.cwd()
        os.chdir(path)  # change working dir to make dir joins easier
        for root, dirs, files in os.walk('.'):
            dst_dir = (destination / root).absolute()
            for d in dirs:
                try:
                    Path(d).mkdir()
                except OSError as e:
                    # Raised when it already exists, but are there other cases?
                    logger.debug('Failed to create subdir {}: {}', d, e)
            for f in files:
                src_file = Path(root) / f
                dst_file = dst_dir / f
                logger.debug('Hardlinking {} to {}', src_file, dst_file)
                try:
                    dst_file.hardlink_to(src_file)
                except OSError as e:
                    logger.debug('Failed to create hardlink for file {}: {}', f, e)
                    if existing == 'fail':
                        raise  # reraise to fail the entry in the calling function

        os.chdir(working_dir)


@event('plugin.register')
def register_plugin():
    plugin.register(Symlink, 'symlink', api_ver=2)
