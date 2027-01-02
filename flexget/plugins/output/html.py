from pathlib import Path

from loguru import logger

from flexget import plugin
from flexget.event import event
from flexget.utils.template import RenderError, get_template, render_from_task

PLUGIN_NAME = 'make_html'

logger = logger.bind(name=PLUGIN_NAME)


class OutputHtml:
    schema = {
        'type': 'object',
        'properties': {'template': {'type': 'string'}, 'file': {'type': 'string'}},
        'required': ['file'],
        'additionalProperties': False,
    }

    def on_task_output(self, task, config):
        # Use the default template if none is specified
        if not config.get('template'):
            config['template'] = 'html.template'

        filename = str(Path(config['template']).expanduser())
        # Output to config directory if absolute path has not been specified
        output = task.manager.config_base / Path(config['file']).expanduser()

        # create the template
        try:
            template = render_from_task(get_template(filename), task)
            logger.verbose('Writing output html to {}', output)
            with output.open('wb') as f:
                f.write(template.encode('utf-8'))
        except RenderError as e:
            logger.error('Error while rendering task {}, Error: {}', task, e)
            raise plugin.PluginError('There was an error rendering the specified template')


@event('plugin.register')
def register_plugin():
    plugin.register(OutputHtml, PLUGIN_NAME, api_ver=2)
