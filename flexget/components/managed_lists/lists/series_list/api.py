from math import ceil

from flask import jsonify, make_response, request

from flexget.api import APIResource, api
from flexget.api.app import (
    APIError,
    BadRequest,
    Conflict,
    NotFoundError,
    base_message_schema,
    etag,
    pagination_headers,
    success_response,
)

from . import db
from .lookup import search_series

series_list_api = api.namespace('series_list', description='Series List operations')


class ObjectsContainer:
    identifiers_object = {
        'type': 'object',
        'additionalProperties': {'type': ['integer', 'string'], 'minLength': 1},
    }

    begin_input = {'type': ['string', 'integer'], 'format': 'episode_or_season_id'}

    input_series = {
        'type': 'object',
        'properties': {
            'series_name': {'type': 'string', 'minLength': 1},
            'series_year': {'type': 'integer'},
            'series_identifiers': identifiers_object,
            'begin': begin_input,
        },
        'required': ['series_name'],
        'additionalProperties': False,
    }

    edit_series = {
        'type': 'object',
        'properties': {'begin': {'oneOf': [begin_input, {'type': 'null'}]}},
        'required': ['begin'],
        'additionalProperties': False,
    }

    series_object = {
        'type': 'object',
        'properties': {
            'id': {'type': 'integer'},
            'added_on': {'type': 'string'},
            'title': {'type': 'string'},
            'year': {'type': ['integer', 'null']},
            'list_id': {'type': 'integer'},
            'series_identifiers': identifiers_object,
            'begin': {'type': ['string', 'null']},
        },
        'required': [
            'id',
            'added_on',
            'title',
            'year',
            'list_id',
            'series_identifiers',
            'begin',
        ],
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

    return_series = {'type': 'array', 'items': series_object}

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
                'series_identifiers': identifiers_object,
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


identifiers_object_schema = api.schema_model(
    'series_list.identifiers_object', ObjectsContainer.identifiers_object
)
input_series_schema = api.schema_model('series_list.input_series', ObjectsContainer.input_series)
edit_series_schema = api.schema_model('series_list.edit_series', ObjectsContainer.edit_series)
series_object_schema = api.schema_model(
    'series_list.series_object', ObjectsContainer.series_object
)
return_series_schema = api.schema_model(
    'series_list.return_series', ObjectsContainer.return_series
)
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

identifiers_doc = (
    'Series identifiers are given as an object, eg. `{"tvdb_id": 1234}`. '
    'See `/series_list/identifiers/` for the supported ones.'
)

begin_doc = (
    '`begin` is the first episode or season to get, in the format of SxxEyy, Sxx, yyyy-mm-dd or an episode '
    'number. It is applied to the series by the `configure_series` plugin, when a task using the list is run.'
)

series_list_parser = api.parser()
series_list_parser.add_argument('name', help='Filter results by list name')

lookup_parser = api.parser()
lookup_parser.add_argument('query', required=True, help='Full or partial name of the series')

series_parser = api.pagination_parser(
    sort_choices=('id', 'added', 'title', 'year'), default='title'
)


def get_list(list_id, session):
    series_list = session.get(db.SeriesListList, list_id)
    if not series_list:
        raise NotFoundError(f'list_id {list_id} does not exist')
    return series_list


def get_series(list_id, series_id, session):
    series = session.get(db.SeriesListSeries, series_id)
    if not series or series.list_id != list_id:
        raise NotFoundError(f'could not find series with id {series_id} in list {list_id}')
    return series


def validate_identifiers(identifiers):
    unsupported = identifiers.keys() - set(db.supported_ids())
    if unsupported:
        raise BadRequest(f'unsupported series identifiers: {", ".join(sorted(unsupported))}')


@series_list_api.route('/')
class SeriesListAPI(APIResource):
    @etag
    @api.response(200, model=return_lists_schema)
    @api.doc(expect=[series_list_parser])
    def get(self, session=None):
        """Get series lists."""
        name = series_list_parser.parse_args()['name']
        query = session.query(db.SeriesListList)
        if name:
            query = query.filter(db.SeriesListList.name.contains(name, autoescape=True))
        return jsonify([series_list.to_dict() for series_list in query])

    @api.validate(list_input_schema)
    @api.response(201, model=list_object_schema)
    @api.response(Conflict)
    def post(self, session=None):
        """Create a new list."""
        name = request.json['name']
        if db.get_list_by_name(name, session):
            raise Conflict(f"list with name '{name}' already exists")
        series_list = db.SeriesListList(name=name)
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
    def delete(self, list_id, session=None):
        """Delete list by ID."""
        session.delete(get_list(list_id, session))
        return success_response('successfully deleted list')


@series_list_api.route('/<int:list_id>/series/')
@api.doc(params={'list_id': 'ID of the list'})
@api.response(NotFoundError)
class SeriesListSeriesAPI(APIResource):
    @etag
    @api.response(200, model=return_series_schema)
    @api.doc(expect=[series_parser])
    def get(self, list_id, session=None):
        """Get series by list ID."""
        args = series_parser.parse_args()
        page, per_page = args['page'], args['per_page']

        get_list(list_id, session)
        query = session.query(db.SeriesListSeries).filter(db.SeriesListSeries.list_id == list_id)
        total_items = query.count()
        if not total_items:
            return jsonify([])
        total_pages = ceil(total_items / per_page)
        if not 1 <= page <= total_pages:
            raise NotFoundError(f'page {page} does not exist')

        order = getattr(db.SeriesListSeries, args['sort_by'])
        if args['order'] == 'desc':
            order = order.desc()
        # Order by id as well to have stable pages when the sorted values are equal
        query = query.order_by(order, db.SeriesListSeries.id)
        start = per_page * (page - 1)
        series = [s.to_dict() for s in query.slice(start, start + per_page)]

        response = jsonify(series)
        response.headers.extend(pagination_headers(total_pages, total_items, len(series), request))
        return response

    @api.validate(model=input_series_schema, description=f'{identifiers_doc} {begin_doc}')
    @api.response(201, model=series_object_schema)
    @api.response(Conflict)
    @api.response(BadRequest)
    def post(self, list_id, session=None):
        """Add series to list by ID."""
        get_list(list_id, session)
        data = request.json
        identifiers = data.get('series_identifiers', {})
        validate_identifiers(identifiers)
        existing = db.find_series(list_id, {**data, **identifiers}, session)
        if existing:
            raise Conflict(
                f'series "{data["series_name"]}" already exists in list {list_id} with id {existing.id}'
            )
        title, year = db.get_name_and_year(data)
        series = db.SeriesListSeries(
            title=title,
            year=year,
            ids=identifiers,
            begin=db.normalize_begin(data.get('begin')),
            list_id=list_id,
        )
        session.add(series)
        session.commit()
        response = jsonify(series.to_dict())
        response.status_code = 201
        return response


@series_list_api.route('/<int:list_id>/series/<int:series_id>/')
@api.doc(params={'list_id': 'ID of the list', 'series_id': 'ID of the series'})
@api.response(NotFoundError)
class SeriesListSingleSeriesAPI(APIResource):
    @etag
    @api.response(200, model=series_object_schema)
    def get(self, list_id, series_id, session=None):
        """Get a series by list ID and series ID."""
        return jsonify(get_series(list_id, series_id, session).to_dict())

    @api.response(200, model=base_message_schema)
    def delete(self, list_id, series_id, session=None):
        """Delete a series by list ID and series ID."""
        session.delete(get_series(list_id, series_id, session))
        return success_response(f'successfully deleted series {series_id}')

    @api.validate(model=identifiers_object_schema, description=identifiers_doc)
    @api.response(200, model=series_object_schema)
    @api.response(BadRequest)
    @api.doc(
        description='Sent series identifiers will override any existing identifiers that the series currently holds'
    )
    def put(self, list_id, series_id, session=None):
        """Set series identifiers."""
        series = get_series(list_id, series_id, session)
        validate_identifiers(request.json)
        series.ids = request.json
        session.commit()
        return jsonify(series.to_dict())

    @api.validate(model=edit_series_schema, description=begin_doc)
    @api.response(200, model=series_object_schema)
    @api.doc(
        description='Set the begin of the series. When it is `null` the list no longer sets it, '
        'a series that already exists in the database is left as it is.'
    )
    def patch(self, list_id, series_id, session=None):
        """Edit a series."""
        series = get_series(list_id, series_id, session)
        series.begin = db.normalize_begin(request.json['begin'])
        session.commit()
        return jsonify(series.to_dict())


@series_list_api.route('/<int:list_id>/series/batch')
@api.doc(params={'list_id': 'ID of the list'})
@api.response(NotFoundError)
class SeriesListBatchAPI(APIResource):
    @api.response(204)
    @api.validate(model=batch_remove_schema)
    def delete(self, list_id, session=None):
        """Remove multiple series."""
        get_list(list_id, session)
        session.query(db.SeriesListSeries).filter(
            db.SeriesListSeries.list_id == list_id,
            db.SeriesListSeries.id.in_(request.json['ids']),
        ).delete()
        return make_response('', 204)


@series_list_api.route('/identifiers/')
class SeriesListIdentifiersAPI(APIResource):
    @api.response(200, model=return_identifiers_schema)
    def get(self, session=None):
        """Get the identifiers that can be used when creating or editing series."""
        return jsonify(db.supported_ids())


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
