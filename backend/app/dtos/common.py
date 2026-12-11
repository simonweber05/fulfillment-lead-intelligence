from pydantic import BaseModel

from app.dtos.jobs import JobRecord


class JobEnqueueResponse(BaseModel):
    job: JobRecord
    created: bool
