"""Loading YAML configuration into validated pydantic models."""

import datetime as dt
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict

DEFAULT_CONFIG_DIR = Path("config")


def load_yaml_model[M: BaseModel](path: Path, model: type[M]) -> M:
    """Parse a YAML file and validate it against `model`."""
    with path.open(encoding="utf-8") as handle:
        payload = yaml.safe_load(handle)
    return model.model_validate(payload)


class DataConfig(BaseModel):
    """Window and locations of the local data store (config/data.yaml)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    store_start: dt.date
    backtest_start: dt.date
    raw_dir: Path
    store_dir: Path
    validation_days: tuple[dt.date, ...] = ()


def load_data_config(config_dir: Path = DEFAULT_CONFIG_DIR) -> DataConfig:
    return load_yaml_model(config_dir / "data.yaml", DataConfig)
