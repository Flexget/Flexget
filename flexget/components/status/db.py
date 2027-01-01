from __future__ import annotations

from datetime import datetime, timedelta

from loguru import logger
from sqlalchemy import Index, func, select
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import DynamicMapped, Mapped, mapped_column, object_session, relationship
from sqlalchemy.schema import ForeignKey

from flexget import db_schema
from flexget.event import event
from flexget.utils.database import with_session
from flexget.utils.sqlalchemy_utils import create_index, drop_index, index_exists

logger = logger.bind(name='status.db')
Base = db_schema.versioned_base('status', 5)


@db_schema.upgrade('status')
def upgrade(ver, session):
    if ver < 3:
        table_name = 'status_execution'
        old_index_name = 'ix_status_execution_task_id_start_end_succeeded'
        if index_exists(table_name, old_index_name, session):
            drop_index(table_name, old_index_name, session)
        # Creates the executions table index
        create_index(table_name, session, 'task_id')
        ver = 3

    # Add composite indexes for better query performance
    if ver < 4:
        table_name = 'status_execution'

        # Index for finding last successful executions with produced > 0
        # This supports queries filtering by task_id, succeeded, and produced with ordering by start
        create_index(table_name, session, 'task_id', 'succeeded', 'produced', 'start')

        # Index for finding latest executions by task_id and start time
        # This supports queries that need the max(start) for each task_id
        create_index(table_name, session, 'task_id', 'start')

        ver = 4

    # Databases created fresh at v4 never ran the step above; the index is now declared on the model
    if ver < 5:
        if not index_exists('status_execution', 'ix_status_execution_task_id_start', session):
            create_index('status_execution', session, 'task_id', 'start')
        ver = 5

    return ver


class StatusTask(Base):
    __tablename__ = 'status_task'
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str | None] = mapped_column('task')
    executions: DynamicMapped[TaskExecution] = relationship(
        back_populates='task', cascade='all, delete-orphan'
    )

    def __repr__(self):
        return f'<StatusTask(id={self.id},name={self.name})>'

    @hybrid_property
    def last_execution_time(self):
        return object_session(self).scalar(
            select(func.max(TaskExecution.start)).where(TaskExecution.task_id == self.id)
        )

    @last_execution_time.expression
    @classmethod
    def last_execution_time(cls):
        return (
            select(func.max(TaskExecution.start))
            .where(TaskExecution.task_id == cls.id)
            .correlate(StatusTask.__table__)
            .label('last_execution_time')
        )

    def to_dict(self):
        last_execution_time = self.last_execution_time
        return {
            'id': self.id,
            'name': self.name,
            'last_execution_time': last_execution_time and last_execution_time.astimezone(),
        }


class TaskExecution(Base):
    __tablename__ = 'status_execution'
    __table_args__ = (Index('ix_status_execution_task_id_start', 'task_id', 'start'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int | None] = mapped_column(ForeignKey('status_task.id'), index=True)
    task: Mapped[StatusTask] = relationship(back_populates='executions')
    start: Mapped[datetime | None]
    end: Mapped[datetime | None]
    succeeded: Mapped[bool | None] = mapped_column(default=True)
    # Entry amounts
    produced: Mapped[int | None]
    accepted: Mapped[int | None]
    rejected: Mapped[int | None]
    failed: Mapped[int | None]
    abort_reason: Mapped[str | None]  # explicitly allows None

    def __repr__(self):
        return f'<TaskExecution(task_id={self.task_id},start={self.start},end={self.end},succeeded={self.succeeded},p={self.produced},a={self.accepted},r={self.rejected},f={self.failed},reason={self.abort_reason})>'

    def to_dict(self):
        return {
            'id': self.id,
            'task_id': self.task_id,
            'start': self.start and self.start.astimezone(),
            'end': self.end and self.end.astimezone(),
            'succeeded': self.succeeded,
            'produced': self.produced,
            'accepted': self.accepted,
            'rejected': self.rejected,
            'failed': self.failed,
            'abort_reason': self.abort_reason,
        }


@event('manager.db_cleanup')
def db_cleanup(manager, session):
    # Purge all status data for non existing tasks
    for status_task in session.query(StatusTask).all():
        if status_task.name not in manager.config['tasks']:
            logger.verbose('Purging obsolete status data for task {}', status_task.name)
            session.delete(status_task)

    # Purge task executions older than 1 year
    result = (
        session
        .query(TaskExecution)
        .filter(TaskExecution.start < datetime.now() - timedelta(days=365))
        .delete()
    )
    if result:
        logger.verbose('Removed {} task executions from history older than 1 year', result)


@with_session
def get_status_tasks(
    start=None, stop=None, order_by='last_execution_time', descending=True, session=None
):
    logger.debug(
        'querying status tasks: start={}, stop={}, order_by={}, descending={}',
        start,
        stop,
        order_by,
        descending,
    )
    query = session.query(StatusTask)
    if descending:
        query = query.order_by(getattr(StatusTask, order_by).desc())
    else:
        query = query.order_by(getattr(StatusTask, order_by))
    return query.slice(start, stop).all()


@with_session
def get_executions_by_task_id(
    task_id,
    start=None,
    stop=None,
    order_by='start',
    descending=True,
    succeeded=None,
    produced=True,
    start_date=None,
    end_date=None,
    session=None,
):
    logger.debug(
        'querying task executions: task_id={}, start={}, stop={}, order_by={}, '
        'descending={}, succeeded={}, produced={}, start_date={}, end_date={}',
        task_id,
        start,
        stop,
        order_by,
        descending,
        succeeded,
        produced,
        start_date,
        end_date,
    )
    query = session.query(TaskExecution).filter(TaskExecution.task_id == task_id)
    if succeeded:
        query = query.filter(TaskExecution.succeeded == succeeded)
    if produced:
        query = query.filter(TaskExecution.produced > 0)
    if start_date:
        query = query.filter(TaskExecution.start >= start_date)
    if end_date:
        query = query.filter(TaskExecution.start <= end_date)
    if descending:
        query = query.order_by(getattr(TaskExecution, order_by).desc())
    else:
        query = query.order_by(getattr(TaskExecution, order_by))
    return query.slice(start, stop).all()
