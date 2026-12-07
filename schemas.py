"""Request models. Field constraints here are the first line of input validation."""
from datetime import date
from typing import Literal

from pydantic import BaseModel, EmailStr, Field, field_validator

StoryStatus = Literal["backlog", "todo", "in_progress", "done"]
TaskStatus = Literal["todo", "in_progress", "done"]
Priority = Literal["low", "medium", "high"]


class _Trimmed(BaseModel):
    @field_validator("*", mode="before")
    @classmethod
    def strip_strings(cls, v):
        return v.strip() if isinstance(v, str) else v


class RegisterIn(_Trimmed):
    name: str = Field(min_length=1, max_length=80)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    invite_code: str | None = None


class LoginIn(_Trimmed):
    email: EmailStr
    password: str = Field(max_length=128)


class ProjectIn(_Trimmed):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)


class ProjectPatch(_Trimmed):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    status: Literal["active", "archived"] | None = None


class StoryIn(_Trimmed):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    status: StoryStatus = "backlog"
    priority: Priority = "medium"
    points: int | None = Field(default=None, ge=0, le=100)


class StoryPatch(_Trimmed):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)
    status: StoryStatus | None = None
    priority: Priority | None = None
    points: int | None = Field(default=None, ge=0, le=100)
    position: int | None = Field(default=None, ge=0)


class TaskIn(_Trimmed):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    status: TaskStatus = "todo"
    assignee_id: int | None = None
    due_date: date | None = None


class TaskPatch(_Trimmed):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)
    status: TaskStatus | None = None
    assignee_id: int | None = None
    due_date: date | None = None
    position: int | None = Field(default=None, ge=0)
