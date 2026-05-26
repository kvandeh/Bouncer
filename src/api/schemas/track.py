from pydantic import BaseModel


class TrackResult(BaseModel):
    id: str
    name: str
    artists: list[str]
    cover: str
    explicit: bool


class RequestTrackBody(BaseModel):
    track_id: str
