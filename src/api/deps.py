from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from api.modules.data import get_db

Db = Annotated[AsyncSession, Depends(get_db)]
