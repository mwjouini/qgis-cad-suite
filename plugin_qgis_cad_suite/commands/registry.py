# -*- coding: utf-8 -*-
"""
Central Command Registry for QGIS CAD Suite.
Maintains mapping of AutoCAD command names and shortcut aliases to Python command classes.
"""

from typing import Dict, Type, List, Optional, Tuple
from .base_command import CadCommand
from .line_command import LineCommand
from .circle_command import CircleCommand
from .polyline_command import PolylineCommand
from .modify_commands import (
    OffsetCommand,
    FilletCommand,
    RotateCommand,
    ScaleCommand,
    MirrorCommand,
)
from .draw_commands import (
    RectangleCommand,
    ArcCommand,
    PolygonCommand,
    EllipseCommand,
    HatchCommand,
    RevcloudCommand,
    PointCommand,
)
from .modify_more_commands import (
    MoveCommand,
    CopyCommand,
    EraseCommand,
    ChamferCommand,
    TrimCommand,
    ExtendCommand,
    ArrayCommand,
    ExplodeCommand,
    StretchCommand,
    BreakCommand,
    CopyBaseCommand,
)
from .annotation_commands import (
    TextCommand,
    MTextCommand,
    DimensionCommand,
    DimLinearCommand,
    DimAlignedCommand,
    DimRadiusCommand,
    DimDiameterCommand,
    DimAngularCommand,
    LeaderCommand,
    MLeaderCommand,
    GisLeaderCommand,
    TableCommand,
)
from .utility_commands import (
    MeasureCommand,
    CalcCommand,
    QuickSelectCommand,
    OverkillCommand,
    BlockCommand,
    InsertCommand,
    AreaCommand,
    PurgeCommand,
    UnitsCommand,
    ZoomCommand,
    PanCommand,
    RegenCommand,
    JoinCommand,
    SplineCommand,
    IdCommand,
    ListCommand,
    UndoCommand,
    RedoCommand,
    LayerCommand,
    PropertiesCommand,
    OptionsCommand,
    LayFrzCommand,
    LayThwCommand,
    LayOffCommand,
    LayLckCommand,
    LayUlkCommand,
    LayIsoCommand,
    LayUnisoCommand,
)


class CommandRegistry:
    """
    Registry holding command definitions, aliases and instantiation factory.
    """

    def __init__(self):
        self._commands: Dict[str, Type[CadCommand]] = {}
        self._aliases: Dict[str, str] = {}
        self.register_defaults()

    def register_defaults(self):
        """Register all default built-in CAD commands and standard aliases."""
        default_classes = [
            LineCommand,
            CircleCommand,
            PolylineCommand,
            OffsetCommand,
            FilletCommand,
            RotateCommand,
            ScaleCommand,
            MirrorCommand,
            RectangleCommand,
            ArcCommand,
            PolygonCommand,
            EllipseCommand,
            HatchCommand,
            RevcloudCommand,
            PointCommand,
            MoveCommand,
            CopyCommand,
            EraseCommand,
            ChamferCommand,
            TrimCommand,
            ExtendCommand,
            ArrayCommand,
            ExplodeCommand,
            StretchCommand,
            BreakCommand,
            CopyBaseCommand,
            TextCommand,
            MTextCommand,
            DimensionCommand,
            DimLinearCommand,
            DimAlignedCommand,
            DimRadiusCommand,
            DimDiameterCommand,
            DimAngularCommand,
            LeaderCommand,
            MLeaderCommand,
            GisLeaderCommand,
            TableCommand,
            MeasureCommand,
            CalcCommand,
            QuickSelectCommand,
            OverkillCommand,
            BlockCommand,
            InsertCommand,
            AreaCommand,
            PurgeCommand,
            UnitsCommand,
            ZoomCommand,
            PanCommand,
            RegenCommand,
            JoinCommand,
            SplineCommand,
            IdCommand,
            ListCommand,
            UndoCommand,
            RedoCommand,
            LayerCommand,
            PropertiesCommand,
            OptionsCommand,
            LayFrzCommand,
            LayThwCommand,
            LayOffCommand,
            LayLckCommand,
            LayUlkCommand,
            LayIsoCommand,
            LayUnisoCommand,
        ]

        for cls in default_classes:
            self.register_command(cls)
        __import__(__package__ + ".interop_commands", fromlist=["x"]).register_interop_commands(self)

    def register_command(self, command_class: Type[CadCommand]):
        """Register a command class along with its declared name and aliases."""
        canonical_name = command_class.NAME.upper()
        self._commands[canonical_name] = command_class

        # Register primary name alias
        self._aliases[canonical_name] = canonical_name

        # Register short aliases (e.g. L -> LINE)
        for alias in command_class.ALIASES:
            self._aliases[alias.upper()] = canonical_name

    def get_command_class(self, input_keyword: str) -> Optional[Type[CadCommand]]:
        """Resolve command class from input name or alias."""
        norm = input_keyword.strip().upper()
        canonical = self._aliases.get(norm)
        if canonical and canonical in self._commands:
            return self._commands[canonical]
        return None

    def get_all_aliases(self) -> Dict[str, str]:
        """Return dict of all registered aliases -> canonical command name."""
        return dict(self._aliases)

    def list_commands(self) -> List[str]:
        """Return list of canonical command names."""
        return sorted(list(self._commands.keys()))

    def get_completions(self, prefix: str) -> List[Tuple[str, str]]:
        """Return matching (canonical_name, description) pairs for CLI autocomplete."""
        norm = (prefix or "").strip().upper()
        if not norm:
            return []
        seen = set()
        results: List[Tuple[str, str]] = []
        # Exact alias matches first
        if norm in self._aliases:
            canon = self._aliases[norm]
            cls = self._commands.get(canon)
            if cls is not None:
                seen.add(canon)
                results.append((canon, getattr(cls, "DESCRIPTION", "")))
        for alias, canon in sorted(self._aliases.items()):
            if canon in seen:
                continue
            if alias.startswith(norm) or canon.startswith(norm):
                cls = self._commands.get(canon)
                if cls is not None:
                    seen.add(canon)
                    results.append((canon, getattr(cls, "DESCRIPTION", "")))
        return results
