from datetime import datetime

from sqlalchemy.orm import Mapped, mapped_column

from flexget.db_schema import versioned_base

Base = versioned_base('myepisodes', 0)


class MyEpisodesInfo(Base):
    """Cache of series name to MyEpisodes show id lookups."""

    __tablename__ = 'myepisodes'

    id: Mapped[int] = mapped_column(primary_key=True)
    series_name: Mapped[str | None] = mapped_column(unique=True)
    myepisodes_id: Mapped[int | None] = mapped_column(unique=True)
    updated: Mapped[datetime | None] = mapped_column(default=datetime.now)

    def __init__(self, series_name, myepisodes_id):
        self.series_name = series_name
        self.myepisodes_id = myepisodes_id

    def __repr__(self):
        return (
            f'<MyEpisodesInfo(series_name={self.series_name}, myepisodes_id={self.myepisodes_id})>'
        )
