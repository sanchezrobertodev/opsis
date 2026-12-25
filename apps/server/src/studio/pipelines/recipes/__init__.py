"""Built-in recipes, by id."""

from __future__ import annotations

from studio.pipelines.recipe import Recipe
from studio.pipelines.recipes.character_figure import CharacterFigureRecipe
from studio.pipelines.recipes.character_look import CharacterLookRecipe
from studio.pipelines.recipes.character_photos import CharacterPhotosRecipe
from studio.pipelines.recipes.character_sheet import CharacterSheetRecipe
from studio.pipelines.recipes.cinema import (
    CinemaEditRecipe,
    CinemaExportRecipe,
    CinemaExtendRecipe,
    CinemaFinishRecipe,
    CinemaFramesRecipe,
    CinemaSceneRecipe,
    CinemaTakesRecipe,
)
from studio.pipelines.recipes.cinema_cast import CinemaCastRecipe
from studio.pipelines.recipes.compare import CompareRecipe
from studio.pipelines.recipes.dub import DubRecipe
from studio.pipelines.recipes.face_swap import FaceSwapRecipe
from studio.pipelines.recipes.faceless import FacelessRecipe
from studio.pipelines.recipes.jutsu3d import Jutsu3dRecipe
from studio.pipelines.recipes.keyframe import KeyframeRecipe
from studio.pipelines.recipes.lora_train import LoraTrainRecipe
from studio.pipelines.recipes.music_video import MusicVideoRecipe
from studio.pipelines.recipes.object_swap import ObjectSwapRecipe
from studio.pipelines.recipes.revoice import RevoiceRecipe
from studio.pipelines.recipes.sequence import SequenceRecipe
from studio.pipelines.recipes.talking import TalkingShotRecipe
from studio.pipelines.recipes.vlog import VlogRecipe

RECIPES: dict[str, Recipe] = {r.id: r for r in (
    SequenceRecipe(), CompareRecipe(), KeyframeRecipe(), FacelessRecipe(), ObjectSwapRecipe(), TalkingShotRecipe(),
    CinemaFramesRecipe(), CinemaTakesRecipe(), CinemaSceneRecipe(), CinemaExtendRecipe(), CinemaEditRecipe(),
    CinemaFinishRecipe(), CinemaExportRecipe(), CinemaCastRecipe(), Jutsu3dRecipe(), LoraTrainRecipe(), VlogRecipe(), MusicVideoRecipe(), RevoiceRecipe(), DubRecipe(), FaceSwapRecipe(),
    CharacterSheetRecipe(), CharacterPhotosRecipe(), CharacterLookRecipe(), CharacterFigureRecipe(),
)}


def get_recipe(recipe_id: str) -> Recipe | None:
    return RECIPES.get(recipe_id)
