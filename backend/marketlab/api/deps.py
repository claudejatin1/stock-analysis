from typing import Annotated

from fastapi import Depends
from starlette.requests import HTTPConnection

from ..core import Core, Runtime


def get_core(conn: HTTPConnection) -> Core:
    return conn.app.state.core


def get_runtime(conn: HTTPConnection) -> Runtime:
    return conn.app.state.core.rt


C = Annotated[Core, Depends(get_core)]
R = Annotated[Runtime, Depends(get_runtime)]
