"""Base of the response models of the OpenAPI schema.

`extra="allow"`: a model DOCUMENTS the fields the front relies on and never removes one from an
answer — adding a field to a view must not require touching its model to be served."""
from pydantic import BaseModel, ConfigDict


class ApiModel(BaseModel):
  model_config = ConfigDict(extra="allow")
