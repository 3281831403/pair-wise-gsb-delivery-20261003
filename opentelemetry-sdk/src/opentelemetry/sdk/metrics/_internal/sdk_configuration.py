# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

# pylint: disable=unused-import

from collections.abc import Sequence
from dataclasses import dataclass, field

# This kind of import is needed to avoid Sphinx errors.
import opentelemetry.sdk.metrics
import opentelemetry.sdk.resources


@dataclass
class SdkConfiguration:
    exemplar_filter: "opentelemetry.sdk.metrics.ExemplarFilter"
    resource: "opentelemetry.sdk.resources.Resource"
    views: Sequence["opentelemetry.sdk.metrics.view.View"]
    view_conflict_policy: "opentelemetry.sdk.metrics.view.ViewConflictPolicy" = field(
        default_factory=lambda: opentelemetry.sdk.metrics.view.ViewConflictPolicy.KEEP
    )
