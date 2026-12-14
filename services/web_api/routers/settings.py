from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

router = APIRouter()


class OutputDirectoryRequest(BaseModel):
    directory: str = Field(min_length=1, max_length=4096)


@router.get("/output")
def get_output_settings(request: Request):
    return request.app.state.output_settings.view()


@router.put("/output")
def set_output_settings(request: Request, body: OutputDirectoryRequest):
    try:
        return request.app.state.output_settings.change(
            body.directory, request.app.state.capture_service, request.app.state.hsi_service,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=422, detail="Не удалось сохранить настройку. Проверьте доступ на запись к выбранной папке и папке данных программы.") from exc
