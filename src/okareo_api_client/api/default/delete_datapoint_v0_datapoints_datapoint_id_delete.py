from http import HTTPStatus
from typing import Any, cast
from urllib.parse import quote
from uuid import UUID

import httpx

from ... import errors
from ...client import AuthenticatedClient, Client
from ...models.error_response import ErrorResponse
from ...types import Response


def _get_kwargs(
    datapoint_id: UUID,
    *,
    api_key: str,
) -> dict[str, Any]:
    headers: dict[str, Any] = {}
    headers["api-key"] = api_key

    _kwargs: dict[str, Any] = {
        "method": "delete",
        "url": "/v0/datapoints/{datapoint_id}".format(
            datapoint_id=quote(str(datapoint_id), safe=""),
        ),
    }

    _kwargs["headers"] = headers
    return _kwargs


def _parse_response(*, client: AuthenticatedClient | Client, response: httpx.Response) -> Any | ErrorResponse | None:
    if response.status_code == 204:
        response_204 = cast(Any, None)
        return response_204

    if response.status_code == 400:
        response_400 = ErrorResponse.from_dict(response.json())

        return response_400

    if response.status_code == 401:
        response_401 = ErrorResponse.from_dict(response.json())

        return response_401

    if response.status_code == 404:
        response_404 = ErrorResponse.from_dict(response.json())

        return response_404

    if response.status_code == 422:
        response_422 = ErrorResponse.from_dict(response.json())

        return response_422

    if client.raise_on_unexpected_status:
        raise errors.UnexpectedStatus(response.status_code, response.content)
    else:
        return None


def _build_response(*, client: AuthenticatedClient | Client, response: httpx.Response) -> Response[Any | ErrorResponse]:
    return Response(
        status_code=HTTPStatus(response.status_code),
        content=response.content,
        headers=response.headers,
        parsed=_parse_response(client=client, response=response),
    )


def sync_detailed(
    datapoint_id: UUID,
    *,
    client: AuthenticatedClient | Client,
    api_key: str,
) -> Response[Any | ErrorResponse]:
    """Delete Datapoint

     Delete a single monitoring datapoint and its associated data.

    Cascades (app-side) to the datapoint's voice-file audio blob so no PII audio
    is left orphaned in storage, then removes the datapoint's child rows and the
    datapoint itself.

    Datapoints that belong to a test run are rejected with 409 — those are
    deleted from the test run view so the whole run stays consistent.

    Returns: 204 status code on successful deletion.

    Args:
        datapoint_id (UUID): The ID of the datapoint
        api_key (str):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[Any | ErrorResponse]
    """

    kwargs = _get_kwargs(
        datapoint_id=datapoint_id,
        api_key=api_key,
    )

    response = client.get_httpx_client().request(
        **kwargs,
    )

    return _build_response(client=client, response=response)


def sync(
    datapoint_id: UUID,
    *,
    client: AuthenticatedClient | Client,
    api_key: str,
) -> Any | ErrorResponse | None:
    """Delete Datapoint

     Delete a single monitoring datapoint and its associated data.

    Cascades (app-side) to the datapoint's voice-file audio blob so no PII audio
    is left orphaned in storage, then removes the datapoint's child rows and the
    datapoint itself.

    Datapoints that belong to a test run are rejected with 409 — those are
    deleted from the test run view so the whole run stays consistent.

    Returns: 204 status code on successful deletion.

    Args:
        datapoint_id (UUID): The ID of the datapoint
        api_key (str):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Any | ErrorResponse
    """

    return sync_detailed(
        datapoint_id=datapoint_id,
        client=client,
        api_key=api_key,
    ).parsed


async def asyncio_detailed(
    datapoint_id: UUID,
    *,
    client: AuthenticatedClient | Client,
    api_key: str,
) -> Response[Any | ErrorResponse]:
    """Delete Datapoint

     Delete a single monitoring datapoint and its associated data.

    Cascades (app-side) to the datapoint's voice-file audio blob so no PII audio
    is left orphaned in storage, then removes the datapoint's child rows and the
    datapoint itself.

    Datapoints that belong to a test run are rejected with 409 — those are
    deleted from the test run view so the whole run stays consistent.

    Returns: 204 status code on successful deletion.

    Args:
        datapoint_id (UUID): The ID of the datapoint
        api_key (str):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[Any | ErrorResponse]
    """

    kwargs = _get_kwargs(
        datapoint_id=datapoint_id,
        api_key=api_key,
    )

    response = await client.get_async_httpx_client().request(**kwargs)

    return _build_response(client=client, response=response)


async def asyncio(
    datapoint_id: UUID,
    *,
    client: AuthenticatedClient | Client,
    api_key: str,
) -> Any | ErrorResponse | None:
    """Delete Datapoint

     Delete a single monitoring datapoint and its associated data.

    Cascades (app-side) to the datapoint's voice-file audio blob so no PII audio
    is left orphaned in storage, then removes the datapoint's child rows and the
    datapoint itself.

    Datapoints that belong to a test run are rejected with 409 — those are
    deleted from the test run view so the whole run stays consistent.

    Returns: 204 status code on successful deletion.

    Args:
        datapoint_id (UUID): The ID of the datapoint
        api_key (str):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Any | ErrorResponse
    """

    return (
        await asyncio_detailed(
            datapoint_id=datapoint_id,
            client=client,
            api_key=api_key,
        )
    ).parsed
