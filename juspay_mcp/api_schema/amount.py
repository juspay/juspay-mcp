# Copyright 2025 Juspay
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0.txt

import re
from typing import Annotated

from pydantic import AfterValidator
from pydantic_core import PydanticCustomError

_DECIMAL = re.compile(r"[0-9]+(\.[0-9]+)?")


def _positive_decimal(value: str) -> str:
    if not _DECIMAL.fullmatch(value) or not value.strip("0."):
        raise PydanticCustomError("positive_decimal_required", "Amount must be a decimal greater than zero")
    return value


# A money amount sent as a string, e.g. "100.00".
PositiveAmount = Annotated[str, AfterValidator(_positive_decimal)]
