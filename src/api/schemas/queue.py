from pydantic import BaseModel


class CreateQueueRequest(BaseModel):
    name: str | None = None


class SetInstructionRequest(BaseModel):
    prompt: str
    threshold: float = 0.35
