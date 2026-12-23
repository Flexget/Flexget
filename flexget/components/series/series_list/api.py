from flask import jsonify, make_response, request
from sqlalchemy.orm.exc import NoResultFound

from flexget.api import APIResource, api
from flexget.api.app import (
    APIError,
    BadRequest,
    Conflict,
    NotFoundError,
    base_message_schema,
    etag,
    success_response,
)
from flexget.components.series.api import ObjectsContainer as SeriesOC
from flexget.components.series.api import (
    ep_identifier_doc,
    series_details,
    set_begin,
    show_details_schema,
    update_identifiers,
)
from flexget.components.series.db import show_by_id
from flexget.entry import Entry

from . import db
from .lookup import search_series

series_list_api = api.namespace(
    'series_list',
    description='Series List operations. Use `/series/?list_id=` to get the series on a list',
)


class ObjectsContainer:
    input_series = {
        'type': 'object',
        'properties': {
            'series_id': {'type': 'integer'},
            'series_name': {'type': 'string', 'minLength': 1},
            'series_year': {'type': 'integer'},
            'series_identifiers': SeriesOC.identifiers_object,
            'begin': {'type': ['string', 'integer'], 'format': 'episode_or_season_id'},
            'allow_similar': {'type': 'boolean'},
        },
        'oneOf': [{'required': ['series_id']}, {'required': ['series_name']}],
        'additionalProperties': False,
    }

    # Response when a similar series exists
    conflict_object = {
        'type': 'object',
        'properties': {
            'status_code': {'type': 'integer'},
            'message': {'type': 'string'},
            'status': {'type': 'string'},
            'similar': {
                'type': 'array',
                'items': {
                    'type': 'object',
                    'properties': {'id': {'type': 'integer'}, 'name': {'type': 'string'}},
                    'required': ['id', 'name'],
                    'additionalProperties': False,
                },
            },
        },
        'required': ['status_code', 'message', 'status'],
        'additionalProperties': False,
    }

    list_object = {
        'type': 'object',
        'properties': {
            'id': {'type': 'integer'},
            'added_on': {'type': 'string'},
            'name': {'type': 'string'},
        },
        'required': ['id', 'added_on', 'name'],
        'additionalProperties': False,
    }

    list_input = {
        'type': 'object',
        'properties': {'name': {'type': 'string', 'minLength': 1}},
        'required': ['name'],
        'additionalProperties': False,
    }

    return_lists = {'type': 'array', 'items': list_object}

    return_identifiers = {'type': 'array', 'items': {'type': 'string'}}

    lookup_results = {
        'type': 'array',
        'items': {
            'type': 'object',
            'properties': {
                'provider': {'type': 'string'},
                'title': {'type': 'string'},
                'year': {'type': ['integer', 'null']},
                'series_identifiers': SeriesOC.identifiers_object,
            },
            'required': ['provider', 'title', 'year', 'series_identifiers'],
            'additionalProperties': False,
        },
    }

    batch_remove_object = {
        'type': 'object',
        'properties': {
            'ids': {
                'type': 'array',
                'items': {'type': 'integer'},
                'uniqueItems': True,
                'minItems': 1,
            }
        },
        'required': ['ids'],
        'additionalProperties': False,
    }


input_series_schema = api.schema_model('series_list.input_series', ObjectsContainer.input_series)
conflict_schema = api.schema_model('series_list.conflict', ObjectsContainer.conflict_object)
list_object_schema = api.schema_model('series_list.list_object', ObjectsContainer.list_object)
list_input_schema = api.schema_model('series_list.list_input', ObjectsContainer.list_input)
return_lists_schema = api.schema_model('series_list.return_lists', ObjectsContainer.return_lists)
return_identifiers_schema = api.schema_model(
    'series_list.return_identifiers', ObjectsContainer.return_identifiers
)
lookup_results_schema = api.schema_model(
    'series_list.lookup_results', ObjectsContainer.lookup_results
)
batch_remove_schema = api.schema_model(
    'series_list.batch_remove_object', ObjectsContainer.batch_remove_object
)

add_series_doc = (
    'Add a series by name, or one that is already in the database by `series_id`. Series identifiers are given as '
    'an object, eg. `{"tvdb_id": 1234}`. See `/series_list/identifiers/` for the supported ones. '
    f'`begin` is the first episode or season to get, {ep_identifier_doc}. '
    'When the database has a series that differs only by the year, such as `Castle` and `Castle (2009)`, nothing is '
    'added and the response has them in `similar`. Add one of those by its id, or use `allow_similar`.'
)

series_list_parser = api.parser()
series_list_parser.add_argument('name', help='Filter results by list name')

lookup_parser = api.parser()
lookup_parser.add_argument('query', required=True, help='Full or partial name of the series')


def get_list(list_id, session):
    series_list = session.get(db.SeriesList, list_id)
    if not series_list:
        raise NotFoundError(f'list_id {list_id} does not exist')
    return series_list


def get_or_create_series(data, session):
    if 'series_id' in data:
        try:
            return show_by_id(data['series_id'], session=session)
        except NoResultFound:
            raise NotFoundError(f'Show with ID {data["series_id"]} not found')
    entry = Entry(title=data['series_name'], url='', series_name=data['series_name'])
    if 'series_year' in data:
        entry['series_year'] = data['series_year']
    entry.update(data.get('series_identifiers', {}))
    series = db.find_series(entry, session)
    if series:
        return series
    name = db.get_series_name(entry)
    similar = db.find_similar(name, session)
    if similar and not data.get('allow_similar'):
        raise Conflict(
            f'`{name}` may be the same series as `{similar[0].name}`, which is already in the database',
            payload={'similar': [{'id': s.id, 'name': s.name} for s in similar]},
        )
    return db.create_series(name, session)


@series_list_api.route('/')
class SeriesListAPI(APIResource):
    @etag
    @api.response(200, model=return_lists_schema)
    @api.doc(expect=[series_list_parser])
    def get(self, session=None):
        """Get series lists."""
        name = series_list_parser.parse_args()['name']
        query = session.query(db.SeriesList)
        if name:
            query = query.filter(db.SeriesList.name.contains(name, autoescape=True))
        return jsonify([series_list.to_dict() for series_list in query])

    @api.validate(list_input_schema)
    @api.response(201, model=list_object_schema)
    @api.response(Conflict)
    def post(self, session=None):
        """Create a new list."""
        name = request.json['name']
        if db.get_list_by_name(name, session):
            raise Conflict(f"list with name '{name}' already exists")
        series_list = db.SeriesList(name=name)
        session.add(series_list)
        session.commit()
        response = jsonify(series_list.to_dict())
        response.status_code = 201
        return response


@series_list_api.route('/<int:list_id>/')
@api.doc(params={'list_id': 'ID of the list'})
@api.response(NotFoundError)
class SeriesListListAPI(APIResource):
    @etag
    @api.response(200, model=list_object_schema)
    def get(self, list_id, session=None):
        """Get list by ID."""
        return jsonify(get_list(list_id, session).to_dict())

    @api.response(200, model=base_message_schema)
    @api.doc(description='The series that were on the list are not removed from the database')
    def delete(self, list_id, session=None):
        """Delete list by ID."""
        session.delete(get_list(list_id, session))
        return success_response('successfully deleted list')


@series_list_api.route('/<int:list_id>/series/')
@api.doc(params={'list_id': 'ID of the list'})
@api.response(NotFoundError)
class SeriesListSeriesAPI(APIResource):
    @api.validate(model=input_series_schema, description=add_series_doc)
    @api.response(201, model=show_details_schema)
    @api.response(409, 'Already on the list, or a similar series exists', model=conflict_schema)
    @api.response(BadRequest)
    def post(self, list_id, session=None):
        """Add series to list by ID."""
        series_list = get_list(list_id, session)
        data = request.json
        series = get_or_create_series(data, session)
        if any(member.list_id == list_id for member in series.list_memberships):
            raise Conflict(f'series `{series.name}` already exists in list `{series_list.name}`')
        update_identifiers(series, data.get('series_identifiers', {}))
        if 'begin' in data:
            set_begin(series, data['begin'])
        db.add_to_list(series, series_list)
        session.commit()
        if 'begin' in data:
            # Make tasks reconsider entries they have already seen
            self.manager.config_changed()
        response = jsonify(series_details(series, begin=True, latest=True))
        response.status_code = 201
        return response


@series_list_api.route('/<int:list_id>/series/<int:series_id>/')
@api.doc(params={'list_id': 'ID of the list', 'series_id': 'ID of the series'})
@api.response(NotFoundError)
class SeriesListSingleSeriesAPI(APIResource):
    @api.response(200, model=base_message_schema)
    @api.doc(description='The series itself is not removed from the database')
    def delete(self, list_id, series_id, session=None):
        """Remove a series from list by list ID and series ID."""
        member = session.get(db.SeriesListMember, (list_id, series_id))
        if not member:
            raise NotFoundError(f'could not find series with id {series_id} in list {list_id}')
        session.delete(member)
        return success_response(f'successfully removed series {series_id} from list {list_id}')


@series_list_api.route('/<int:list_id>/series/batch')
@api.doc(params={'list_id': 'ID of the list'})
@api.response(NotFoundError)
class SeriesListBatchAPI(APIResource):
    @api.response(204)
    @api.validate(model=batch_remove_schema)
    def delete(self, list_id, session=None):
        """Remove multiple series from list."""
        get_list(list_id, session)
        session.query(db.SeriesListMember).filter(
            db.SeriesListMember.list_id == list_id,
            db.SeriesListMember.series_id.in_(request.json['ids']),
        ).delete()
        return make_response('', 204)


@series_list_api.route('/identifiers/')
class SeriesListIdentifiersAPI(APIResource):
    @api.response(200, model=return_identifiers_schema)
    def get(self, session=None):
        """Get the identifiers that can be used when creating or editing series."""
        return jsonify(db.supported_identifiers())


@series_list_api.route('/lookup/')
class SeriesListLookupAPI(APIResource):
    @etag(cache_age=3600)
    @api.response(200, model=lookup_results_schema)
    @api.response(BadRequest)
    @api.response(APIError)
    @api.doc(expect=[lookup_parser])
    def get(self, session=None):
        """Search online for series that can be added to a list."""
        query = lookup_parser.parse_args()['query'].strip()
        if not query:
            raise BadRequest('query must not be empty')
        try:
            return jsonify(search_series(query))
        except LookupError as e:
            raise APIError(e.args[0])
