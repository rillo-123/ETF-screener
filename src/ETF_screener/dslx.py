"""Safe interpreter for the initial candle-oriented DSLX strategy subset.

DSLX intentionally has its own parser and evaluator.  It never delegates source
text to Python ``eval`` and does not alter the separate legacy ``.dsl`` execution
path.  DSLX strategies themselves use named candle definitions and ordered
``entrystruct`` / ``exitstruct`` patterns only.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Callable, Iterable, cast

import numpy as np
import pandas as pd

from ETF_screener.slope import RegressionTrend, log_regression_trend, normalized_slope


class DSLXError(ValueError):
    """Base class for DSLX parse and evaluation errors."""


class DSLXSyntaxError(DSLXError):
    """Raised when DSLX source cannot be parsed."""


class DSLXEvaluationError(DSLXError):
    """Raised for a valid expression that cannot be evaluated."""


class InsufficientHistory(DSLXEvaluationError):
    """Raised when a candle operation needs bars before the series begins."""


@dataclass(frozen=True)
class Match:
    """One strategy match, retaining the ticker and focal candle provenance."""

    strategy: str
    ticker: str
    candle: "Candle"
    age: int
    timestamp: object | None = None
    pattern: tuple[tuple[str, "Candle"], ...] = ()

    def as_dict(self) -> dict[str, object]:
        try:
            rsi = float(self.candle.rsi(14))
        except InsufficientHistory:
            rsi = None
        record: dict[str, object] = {
            "strategy": self.strategy,
            "ticker": self.ticker,
            "timestamp": self.timestamp,
            "age": self.age,
            "open": self.candle.open,
            "high": self.candle.high,
            "low": self.candle.low,
            "close": self.candle.close,
            "volume": self.candle.volume,
            "rsi": rsi,
        }
        if self.pattern:
            record["candles"] = [
                {
                    "name": name,
                    "open": candle.open,
                    "high": candle.high,
                    "low": candle.low,
                    "close": candle.close,
                    "volume": candle.volume,
                }
                for name, candle in self.pattern
            ]
        return record


class MatchList(tuple[Match, ...]):
    """Immutable strategy-result collection that preserves match provenance."""

    def __new__(cls, matches: Iterable[Match] = ()) -> "MatchList":
        return super().__new__(cls, tuple(matches))

    def __add__(self, other: object) -> "MatchList":
        if not isinstance(other, MatchList):
            return NotImplemented
        return MatchList((*self, *other))

    def show(self) -> list[dict[str, object]]:
        """Return host-renderable records; the dashboard owns visual display."""
        return [match.as_dict() for match in self]


@dataclass(frozen=True)
class Token:
    kind: str
    value: str
    offset: int


_TOKEN_RE = re.compile(
    r"\s+|//[^\n]*|#[^\n]*|"
    r"(?P<number>\d+(?:_\d{3})*(?:\.\d+)?)|"
    r"(?P<string>\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*')|"
    r"(?P<operator>=>|&&|\|\||>=|<=|==|!=|>|<|[=+\-*/!])|"
    r"(?P<punct>[{}()\[\].,:;])|"
    r"(?P<identifier>[A-Za-z_][A-Za-z0-9_]*)"
)


def tokenize(source: str) -> list[Token]:
    """Turn DSLX source into tokens, rejecting unknown characters."""
    tokens: list[Token] = []
    position = 0
    while position < len(source):
        match = _TOKEN_RE.match(source, position)
        if not match:
            raise DSLXSyntaxError(f"Unexpected character at offset {position}")
        position = match.end()
        kind = match.lastgroup
        if kind is None:
            continue
        tokens.append(Token(kind, match.group(kind), match.start(kind)))
    tokens.append(Token("eof", "", len(source)))
    return tokens


@dataclass(frozen=True)
class Literal:
    value: object


@dataclass(frozen=True)
class Name:
    value: str


@dataclass(frozen=True)
class Attribute:
    target: object
    name: str


@dataclass(frozen=True)
class Call:
    target: object
    args: tuple[object, ...]


@dataclass(frozen=True)
class Unary:
    operator: str
    value: object


@dataclass(frozen=True)
class Binary:
    operator: str
    left: object
    right: object


@dataclass(frozen=True)
class Lambda:
    parameter: str
    body: object


@dataclass(frozen=True)
class Strategy:
    name: str
    entry_price: object | None = None
    entry_execution: str = "next_open"
    exit_execution: str = "next_open"
    source: str = "universe.selected"
    timeframe: str = "1d"
    candle_style: str = "regular"
    scan: str = "latest"
    level_definitions: tuple["LevelDefinition", ...] = ()
    candle_definitions: tuple["CandleDefinition", ...] = ()
    entry_struct: tuple[str, ...] | None = None
    exit_struct: tuple[str, ...] | None = None


@dataclass(frozen=True)
class CandleDefinition:
    """A named candle predicate whose time position is assigned by a struct."""

    name: str
    condition: object
    observations: tuple["ObservationDefinition", ...] = ()


@dataclass(frozen=True)
class ObservationDefinition:
    """One explicitly named causal value exported for a matched candle."""

    name: str
    expression: object


@dataclass(frozen=True)
class LevelDefinition:
    """Configuration for one causal support/resistance level calculation."""

    name: str
    lookback: int
    pivot_span: int
    min_touches: int
    min_separation: int
    zone_width_atr: float
    invalidate_closes: int
    invalidation_atr: float


@dataclass(frozen=True)
class LiquidityClause:
    """One lookback-based liquidity condition for a named universe."""

    metric: str
    sessions: int
    operator: str
    value: float


@dataclass(frozen=True)
class UniverseDefinition:
    """A reusable, pre-strategy universe narrowed by market eligibility."""

    name: str
    source: str
    liquidity: tuple[LiquidityClause, ...]


@dataclass(frozen=True)
class Program:
    universes: tuple[UniverseDefinition, ...]
    strategies: tuple[Strategy, ...]
    runs: tuple[tuple[str, str], ...]
    merges: tuple[tuple[str, str, str], ...]
    shows: tuple[str, ...]


_ROLLING_CALL_COSTS = {
    "ema": 20,
    "sma": 20,
    "volume_ema": 20,
    "rsi": 30,
    "stoch_rsi": 60,
    "atr": 35,
}


def _expression_cost(expression: object) -> int:
    """Estimate evaluation work so pure conjunctions can reject cheaply."""
    if isinstance(expression, Literal):
        return 0
    if isinstance(expression, Name):
        return 1
    if isinstance(expression, Attribute):
        return _expression_cost(expression.target) + 1
    if isinstance(expression, Call):
        call_name = (
            expression.target.value
            if isinstance(expression.target, Name)
            else (
                expression.target.name
                if isinstance(expression.target, Attribute)
                else ""
            )
        )
        period_cost = 0
        if call_name in _ROLLING_CALL_COSTS and expression.args:
            period = expression.args[-1]
            if isinstance(period, Literal) and isinstance(period.value, int):
                period_cost = period.value
        return (
            _ROLLING_CALL_COSTS.get(call_name, 8)
            + period_cost
            + _expression_cost(expression.target)
            + sum(_expression_cost(argument) for argument in expression.args)
        )
    if isinstance(expression, Unary):
        return 1 + _expression_cost(expression.value)
    if isinstance(expression, Binary):
        return (
            1 + _expression_cost(expression.left) + _expression_cost(expression.right)
        )
    if isinstance(expression, Lambda):
        return _expression_cost(expression.body)
    return 1


def _conjunction_terms(expression: object) -> list[object]:
    if isinstance(expression, Binary) and expression.operator == "and":
        return [
            *_conjunction_terms(expression.left),
            *_conjunction_terms(expression.right),
        ]
    return [expression]


def _optimize_conjunctions(expression: object) -> object:
    """Put cheap terms first in side-effect-free ``and`` expressions."""
    if isinstance(expression, Attribute):
        return Attribute(_optimize_conjunctions(expression.target), expression.name)
    if isinstance(expression, Call):
        return Call(
            _optimize_conjunctions(expression.target),
            tuple(_optimize_conjunctions(argument) for argument in expression.args),
        )
    if isinstance(expression, Unary):
        return Unary(expression.operator, _optimize_conjunctions(expression.value))
    if isinstance(expression, Lambda):
        return Lambda(expression.parameter, _optimize_conjunctions(expression.body))
    if not isinstance(expression, Binary):
        return expression
    left = _optimize_conjunctions(expression.left)
    right = _optimize_conjunctions(expression.right)
    optimized = Binary(expression.operator, left, right)
    if expression.operator != "and":
        return optimized
    terms = sorted(_conjunction_terms(optimized), key=_expression_cost)
    result = terms[0]
    for term in terms[1:]:
        result = Binary("and", result, term)
    return result


_IMPLICIT_CANDLE_NAMES = {
    "open",
    "high",
    "low",
    "close",
    "volume",
    "is_green",
    "is_red",
    "is_doji",
    "color",
    "total_length",
    "range",
    "body_length",
    "upper_wick_length",
    "lower_wick_length",
    "has_upper_wick",
    "has_lower_wick",
    "has_both_wicks",
    "has_only_upper_wick",
    "has_only_lower_wick",
    "is_wickless",
    "body_ratio",
    "upper_wick_ratio",
    "lower_wick_ratio",
    "previous",
    "window",
    "within_ema_band",
    "ema",
    "sma",
    "rsi",
    "stoch_rsi",
    "atr",
    "volume_ema",
    "slope",
    "trend",
}

_ANY_STRUCT_MEMBER = "any"


def _expression_names(expression: object | None) -> set[str]:
    """Collect bare identifiers from an expression for semantic validation."""
    if expression is None or isinstance(expression, Literal):
        return set()
    if isinstance(expression, Name):
        return {expression.value}
    if isinstance(expression, Attribute):
        return _expression_names(expression.target)
    if isinstance(expression, Call):
        names = _expression_names(expression.target)
        for argument in expression.args:
            names.update(_expression_names(argument))
        return names
    if isinstance(expression, Unary):
        return _expression_names(expression.value)
    if isinstance(expression, Binary):
        return _expression_names(expression.left) | _expression_names(expression.right)
    if isinstance(expression, Lambda):
        return _expression_names(expression.body) - {expression.parameter}
    return set()


class _Parser:
    def __init__(self, source: str):
        self.tokens = tokenize(source)
        self.index = 0

    @property
    def current(self) -> Token:
        return self.tokens[self.index]

    def accept(self, value: str) -> bool:
        if self.current.value == value:
            self.index += 1
            return True
        return False

    def expect(self, value: str) -> Token:
        if not self.accept(value):
            found = self.current.value or "end of input"
            raise DSLXSyntaxError(
                f"Expected '{value}' at offset {self.current.offset}, found '{found}'"
            )
        return self.tokens[self.index - 1]

    def expect_identifier(self) -> str:
        token = self.current
        if token.kind != "identifier":
            raise DSLXSyntaxError(f"Expected identifier at offset {token.offset}")
        self.index += 1
        return token.value

    def parse_strategy(self, *, require_eof: bool = True) -> Strategy:
        if self.expect_identifier().lower() != "strategy":
            raise DSLXSyntaxError("DSLX source must start with 'strategy'")
        name = self.expect_identifier()
        self.expect("{")
        entry_price: object | None = None
        entry_execution = "next_open"
        exit_execution = "next_open"
        source = "universe.selected"
        timeframe = "1d"
        candle_style = "regular"
        scan = "latest"
        level_definitions: list[LevelDefinition] = []
        candle_definitions: list[CandleDefinition] = []
        entry_struct: tuple[str, ...] | None = None
        exit_struct: tuple[str, ...] | None = None
        while not self.accept("}"):
            keyword = self.expect_identifier().lower()
            if keyword == "execution":
                entry_execution, exit_execution = self.parse_execution()
            elif keyword == "source":
                source = self.parse_dotted_name()
            elif keyword == "candles":
                if self.expect_identifier().lower() != "timeframe":
                    raise DSLXSyntaxError("candles requires a timeframe")
                if self.current.kind != "string":
                    raise DSLXSyntaxError(
                        'candle timeframe must be a string such as "1d"'
                    )
                timeframe = self.current.value[1:-1]
                self.index += 1
                if self.expect_identifier().lower() != "as":
                    raise DSLXSyntaxError(
                        "candles requires 'as regular' or 'as heikin_ashi'"
                    )
                candle_style = self.expect_identifier().lower()
                if candle_style not in {"regular", "heikin_ashi"}:
                    raise DSLXSyntaxError("candle style must be regular or heikin_ashi")
            elif keyword == "scan":
                scan = self.expect_identifier().lower()
                if scan == "within":
                    if self.current.kind != "number" or "." in self.current.value:
                        raise DSLXSyntaxError(
                            "scan within requires a positive candle count"
                        )
                    count = int(self.current.value)
                    self.index += 1
                    if count < 1 or self.expect_identifier().lower() != "candles":
                        raise DSLXSyntaxError(
                            "scan within requires '<positive count> candles'"
                        )
                    scan = f"within:{count}"
                elif scan != "latest":
                    raise DSLXSyntaxError(
                        "scan must be latest or within <count> candles"
                    )
            elif keyword == "candle":
                candle_definitions.append(self.parse_candle_definition())
            elif keyword == "level":
                level_definitions.append(self.parse_level_definition())
            elif keyword in {"entrystruct", "exitstruct"}:
                members, struct_price_expression = self.parse_pattern_struct(
                    allow_price=keyword == "entrystruct"
                )
                if keyword == "entrystruct":
                    if entry_struct is not None:
                        raise DSLXSyntaxError(
                            "A strategy can define only one entrystruct"
                        )
                    entry_struct = members
                    entry_price = struct_price_expression
                else:
                    if exit_struct is not None:
                        raise DSLXSyntaxError(
                            "A strategy can define only one exitstruct"
                        )
                    exit_struct = members
            elif keyword in {"entry", "exit", "match"}:
                raise DSLXSyntaxError(
                    f"Legacy '{keyword} when candle =>' rules are no longer supported; "
                    "define named candle objects and use entrystruct/exitstruct"
                )
            else:
                raise DSLXSyntaxError(f"Unknown strategy section '{keyword}'")
            self.accept(";")
        if require_eof and self.current.kind != "eof":
            raise DSLXSyntaxError(f"Unexpected token at offset {self.current.offset}")
        if entry_struct is None:
            raise DSLXSyntaxError("A strategy needs an entrystruct")
        if exit_struct is None:
            raise DSLXSyntaxError(
                "A strategy needs an exitstruct; use 'exitstruct { pass }' for a no-op exit"
            )
        strategy = Strategy(
            name=name,
            entry_price=entry_price,
            entry_execution=entry_execution,
            exit_execution=exit_execution,
            source=source,
            timeframe=timeframe,
            candle_style=candle_style,
            scan=scan,
            level_definitions=tuple(level_definitions),
            candle_definitions=tuple(candle_definitions),
            entry_struct=entry_struct,
            exit_struct=exit_struct,
        )
        self.validate_pattern_structs(strategy)
        return strategy

    def parse_candle_definition(self) -> CandleDefinition:
        """Parse a named candle predicate and optional exported observations."""
        name = self.expect_identifier()
        if name.lower() == _ANY_STRUCT_MEMBER:
            raise DSLXSyntaxError("'any' is reserved for unconstrained struct candles")
        self.expect("{")
        if self.expect_identifier().lower() != "when":
            raise DSLXSyntaxError(f"Candle '{name}' requires a when condition")
        self.expect("=>")
        condition = _optimize_conjunctions(self.parse_expression())
        self.accept(";")
        observations: list[ObservationDefinition] = []
        if not self.accept("}"):
            if self.expect_identifier().lower() != "observe":
                raise DSLXSyntaxError(
                    f"Candle '{name}' accepts only an observe block after when"
                )
            self.expect("{")
            while not self.accept("}"):
                observation_name = self.expect_identifier()
                self.expect(":")
                observations.append(
                    ObservationDefinition(observation_name, self.parse_expression())
                )
                self.accept(",")
                self.accept(";")
            self.expect("}")
        observation_names = [item.name for item in observations]
        if len(observation_names) != len(set(observation_names)):
            raise DSLXSyntaxError(f"Candle '{name}' observation names must be unique")
        return CandleDefinition(name, condition, tuple(observations))

    def parse_level_definition(self) -> LevelDefinition:
        """Parse one named, causal resistance-level configuration."""
        name = self.expect_identifier()
        self.expect("{")
        integer_fields = {
            "lookback",
            "pivot_span",
            "min_touches",
            "min_separation",
            "invalidate_closes",
        }
        float_fields = {"zone_width_atr", "invalidation_atr"}
        values: dict[str, int | float] = {}
        while not self.accept("}"):
            key = self.expect_identifier().lower()
            if key not in integer_fields | float_fields:
                raise DSLXSyntaxError(f"Unknown level setting '{key}'")
            if key in values:
                raise DSLXSyntaxError(f"Level setting '{key}' is duplicated")
            if self.current.kind != "number":
                raise DSLXSyntaxError(f"Level setting '{key}' must be numeric")
            raw = self.current.value.replace("_", "")
            self.index += 1
            if key in integer_fields:
                if "." in raw:
                    raise DSLXSyntaxError(f"Level setting '{key}' must be an integer")
                values[key] = int(raw)
            else:
                values[key] = float(raw)
            self.accept(",")
            self.accept(";")
        required = integer_fields | float_fields
        missing = required.difference(values)
        if missing:
            raise DSLXSyntaxError(
                f"Level '{name}' is missing settings: {', '.join(sorted(missing))}"
            )
        if any(float(values[key]) <= 0 for key in required):
            raise DSLXSyntaxError("Level settings must be positive")
        if int(values["min_touches"]) < 2:
            raise DSLXSyntaxError("A resistance level requires at least two touches")
        lookback = int(values["lookback"])
        pivot_span = int(values["pivot_span"])
        if lookback < pivot_span * 2 + 1:
            raise DSLXSyntaxError(
                "Level lookback must cover both sides of a confirmed pivot"
            )
        return LevelDefinition(
            name=name,
            lookback=lookback,
            pivot_span=pivot_span,
            min_touches=int(values["min_touches"]),
            min_separation=int(values["min_separation"]),
            zone_width_atr=float(values["zone_width_atr"]),
            invalidate_closes=int(values["invalidate_closes"]),
            invalidation_atr=float(values["invalidation_atr"]),
        )

    def parse_pattern_struct(
        self, *, allow_price: bool
    ) -> tuple[tuple[str, ...], object | None]:
        """Parse an ordered list of named candles; the last member is newest."""
        self.expect("{")
        members: list[str] = []
        price_expression: object | None = None
        passed = False
        while not self.accept("}"):
            name = self.expect_identifier()
            if name.lower() == "at":
                if not allow_price:
                    raise DSLXSyntaxError("Only entrystruct can declare an entry price")
                if price_expression is not None:
                    raise DSLXSyntaxError(
                        "entrystruct can declare only one entry price"
                    )
                price_expression = self.parse_expression()
            elif name.lower() == "pass":
                passed = True
            elif name.lower() == _ANY_STRUCT_MEMBER:
                members.append(_ANY_STRUCT_MEMBER)
            else:
                members.append(name)
            self.accept(",")
            self.accept(";")
        if passed and members:
            raise DSLXSyntaxError("pass cannot be combined with candles in a struct")
        if not members and not passed:
            raise DSLXSyntaxError("A candle struct cannot be empty")
        if allow_price and passed:
            raise DSLXSyntaxError("entrystruct cannot be pass")
        return tuple(members), price_expression

    @staticmethod
    def validate_pattern_structs(strategy: Strategy) -> None:
        """Resolve candle references before a strategy is allowed to run."""
        definitions = {item.name: item for item in strategy.candle_definitions}
        levels = {item.name: item for item in strategy.level_definitions}
        if len(definitions) != len(strategy.candle_definitions):
            raise DSLXSyntaxError("Candle names must be unique within a strategy")
        if len(levels) != len(strategy.level_definitions):
            raise DSLXSyntaxError("Level names must be unique within a strategy")
        if set(definitions).intersection(levels):
            raise DSLXSyntaxError("Candle and level names must be distinct")
        for label, members in (
            ("entrystruct", strategy.entry_struct or ()),
            ("exitstruct", strategy.exit_struct or ()),
        ):
            named_members = tuple(
                member for member in members if member != _ANY_STRUCT_MEMBER
            )
            if len(named_members) != len(set(named_members)):
                raise DSLXSyntaxError(
                    f"{label} cannot contain the same candle more than once"
                )
            for index, member in enumerate(members):
                if member == _ANY_STRUCT_MEMBER:
                    continue
                definition = definitions.get(member)
                if definition is None:
                    raise DSLXSyntaxError(
                        f"{label} references unknown candle '{member}'"
                    )
                expressions = [
                    definition.condition,
                    *(item.expression for item in definition.observations),
                ]
                for reference in set().union(
                    *(_expression_names(expression) for expression in expressions)
                ):
                    if reference == "position":
                        if label != "exitstruct":
                            raise DSLXSyntaxError(
                                f"{label} candle '{member}' cannot reference position"
                            )
                        continue
                    if reference in _IMPLICIT_CANDLE_NAMES or reference == member:
                        continue
                    if reference in levels:
                        continue
                    if reference not in definitions:
                        raise DSLXSyntaxError(
                            f"{label} candle '{member}' references unknown name '{reference}'"
                        )
                    if reference not in members:
                        raise DSLXSyntaxError(
                            f"{label} candle '{member}' references '{reference}', "
                            "but it is not a member of this structure"
                        )
                    if members.index(reference) > index:
                        raise DSLXSyntaxError(
                            f"{label} candle '{member}' cannot reference later candle '{reference}'"
                        )
            if label == "entrystruct" and strategy.entry_struct is not None:
                for reference in _expression_names(strategy.entry_price):
                    if (
                        reference not in named_members
                        and reference not in _IMPLICIT_CANDLE_NAMES
                    ):
                        raise DSLXSyntaxError(
                            f"entrystruct price references unavailable candle '{reference}'"
                        )

    def parse_program(self) -> Program:
        universes: list[UniverseDefinition] = []
        strategies: list[Strategy] = []
        runs: list[tuple[str, str]] = []
        merges: list[tuple[str, str, str]] = []
        shows: list[str] = []
        while self.current.kind != "eof":
            keyword = self.current.value.lower()
            if keyword == "universe":
                universes.append(self.parse_universe())
                self.accept(";")
                continue
            if keyword == "strategy":
                strategies.append(self.parse_strategy(require_eof=False))
                self.accept(";")
                continue
            if keyword == "let":
                self.index += 1
                target = self.expect_identifier()
                self.expect("=")
                value_name = self.expect_identifier()
                if self.accept("."):
                    if self.expect_identifier().lower() != "run":
                        raise DSLXSyntaxError(
                            "A let binding can only call strategy.run()"
                        )
                    self.expect("(")
                    self.expect(")")
                    runs.append((target, value_name))
                elif self.accept("+"):
                    merges.append((target, value_name, self.expect_identifier()))
                else:
                    raise DSLXSyntaxError(
                        "A let binding must run a strategy or combine two MatchLists"
                    )
            else:
                list_name = self.expect_identifier()
                self.expect(".")
                if self.expect_identifier().lower() != "show":
                    raise DSLXSyntaxError(
                        "Only MatchList.show() is allowed at program level"
                    )
                self.expect("(")
                self.expect(")")
                shows.append(list_name)
            self.accept(";")
        names = [universe.name for universe in universes]
        if len(names) != len(set(names)):
            raise DSLXSyntaxError("Universe names must be unique within a program")
        return Program(
            tuple(universes),
            tuple(strategies),
            tuple(runs),
            tuple(merges),
            tuple(shows),
        )

    def parse_universe(self) -> UniverseDefinition:
        """Parse a top-level, data-eligibility universe declaration."""
        if self.expect_identifier().lower() != "universe":
            raise DSLXSyntaxError("Expected a universe declaration")
        name = self.expect_identifier()
        self.expect("{")
        source: str | None = None
        liquidity: list[LiquidityClause] = []
        while not self.accept("}"):
            keyword = self.expect_identifier().lower()
            if keyword == "from":
                if source is not None:
                    raise DSLXSyntaxError("A universe can define only one source")
                source = self.parse_dotted_name()
            elif keyword == "require":
                if self.expect_identifier().lower() != "liquidity":
                    raise DSLXSyntaxError("A universe requirement must be 'liquidity'")
                self.expect("{")
                while not self.accept("}"):
                    metric = self.expect_identifier().lower()
                    if metric not in {
                        "avg_turnover",
                        "median_turnover",
                        "active_sessions",
                    }:
                        raise DSLXSyntaxError(
                            "liquidity supports avg_turnover, median_turnover, and active_sessions"
                        )
                    self.expect("(")
                    if self.current.kind != "number" or "." in self.current.value:
                        raise DSLXSyntaxError(
                            "liquidity lookback must be a positive integer"
                        )
                    sessions = int(self.current.value)
                    self.index += 1
                    if sessions < 1:
                        raise DSLXSyntaxError("liquidity lookback must be positive")
                    self.expect(")")
                    if self.current.value not in {">", ">=", "<", "<=", "==", "!="}:
                        raise DSLXSyntaxError(
                            "liquidity condition requires a comparison operator"
                        )
                    operator = self.current.value
                    self.index += 1
                    if self.current.kind != "number":
                        raise DSLXSyntaxError(
                            "liquidity condition requires a numeric threshold"
                        )
                    value = float(self.current.value)
                    self.index += 1
                    if value < 0:
                        raise DSLXSyntaxError(
                            "liquidity threshold must be non-negative"
                        )
                    liquidity.append(LiquidityClause(metric, sessions, operator, value))
                    self.accept(";")
            else:
                raise DSLXSyntaxError(f"Unknown universe section '{keyword}'")
            self.accept(";")
        if source is None:
            raise DSLXSyntaxError("A universe requires 'from universe.<source>'")
        if not liquidity:
            raise DSLXSyntaxError(
                "A universe requires at least one liquidity condition"
            )
        return UniverseDefinition(name, source, tuple(liquidity))

    def parse_dotted_name(self) -> str:
        parts = [self.expect_identifier()]
        while self.accept("."):
            parts.append(self.expect_identifier())
        return ".".join(parts)

    def parse_execution(self) -> tuple[str, str]:
        self.expect("{")
        values = {"entry": "next_open", "exit": "next_open"}
        while not self.accept("}"):
            key = self.expect_identifier().lower()
            if key not in values:
                raise DSLXSyntaxError("execution accepts only entry and exit settings")
            self.expect(":")
            value = self.expect_identifier().lower()
            if value not in {"next_open", "close"}:
                raise DSLXSyntaxError("execution values must be next_open or close")
            values[key] = value
            self.accept(",")
            self.accept(";")
        return values["entry"], values["exit"]

    def parse_expression(self) -> object:
        return self.parse_or()

    def parse_or(self) -> object:
        expression = self.parse_and()
        while self.current.value.lower() == "or" or self.current.value == "||":
            self.index += 1
            expression = Binary("or", expression, self.parse_and())
        return expression

    def parse_and(self) -> object:
        expression = self.parse_comparison()
        while self.current.value.lower() == "and" or self.current.value == "&&":
            self.index += 1
            expression = Binary("and", expression, self.parse_comparison())
        return expression

    def parse_comparison(self) -> object:
        expression = self.parse_sum()
        comparisons: list[tuple[str, object]] = []
        while self.current.value in {">", ">=", "<", "<=", "==", "!="}:
            operator = self.current.value
            self.index += 1
            comparisons.append((operator, self.parse_sum()))
        if not comparisons:
            return expression
        left = expression
        result: object | None = None
        for operator, right in comparisons:
            comparison = Binary(operator, left, right)
            result = comparison if result is None else Binary("and", result, comparison)
            left = right
        return result

    def parse_sum(self) -> object:
        expression = self.parse_product()
        while self.current.value in {"+", "-"}:
            operator = self.current.value
            self.index += 1
            expression = Binary(operator, expression, self.parse_product())
        return expression

    def parse_product(self) -> object:
        expression = self.parse_unary()
        while self.current.value in {"*", "/"}:
            operator = self.current.value
            self.index += 1
            expression = Binary(operator, expression, self.parse_unary())
        return expression

    def parse_unary(self) -> object:
        if self.current.value in {"-", "+"}:
            operator = self.current.value
            self.index += 1
            return Unary(operator, self.parse_unary())
        if self.current.value.lower() == "not" or self.current.value == "!":
            self.index += 1
            return Unary("not", self.parse_unary())
        return self.parse_lambda_or_postfix()

    def parse_lambda_or_postfix(self) -> object:
        if (
            self.current.kind == "identifier"
            and self.tokens[self.index + 1].value == "=>"
        ):
            parameter = self.current.value
            self.index += 2
            return Lambda(parameter, self.parse_expression())
        return self.parse_postfix()

    def parse_postfix(self) -> object:
        expression = self.parse_primary()
        while True:
            if self.accept("."):
                expression = Attribute(expression, self.expect_identifier())
            elif self.accept("("):
                arguments: list[object] = []
                if not self.accept(")"):
                    while True:
                        arguments.append(self.parse_expression())
                        if self.accept(")"):
                            break
                        self.expect(",")
                expression = Call(expression, tuple(arguments))
            else:
                return expression

    def parse_primary(self) -> object:
        token = self.current
        if token.kind == "number":
            self.index += 1
            return Literal(
                float(token.value) if "." in token.value else int(token.value)
            )
        if token.kind == "string":
            self.index += 1
            return Literal(token.value[1:-1])
        if token.kind == "identifier":
            self.index += 1
            value = token.value.lower()
            if value == "true":
                return Literal(True)
            if value == "false":
                return Literal(False)
            if value == "pass":
                return Literal(False)
            return Name(token.value)
        if self.accept("("):
            expression = self.parse_expression()
            self.expect(")")
            return expression
        raise DSLXSyntaxError(f"Expected expression at offset {token.offset}")


def parse_strategy(source: str) -> Strategy:
    """Parse one DSLX strategy declaration."""
    return _Parser(source).parse_strategy()


def parse_program(source: str) -> Program:
    """Parse a DSLX module containing strategies and run/show statements."""
    return _Parser(source).parse_program()


class ValueSequence:
    """A safe, ordered sequence of numeric candle values."""

    def __init__(self, values: Iterable[float]):
        self.values = tuple(float(value) for value in values)

    def max(self) -> float:
        if not self.values:
            raise InsufficientHistory("Cannot take max of an empty candle window")
        return max(self.values)

    def min(self) -> float:
        if not self.values:
            raise InsufficientHistory("Cannot take min of an empty candle window")
        return min(self.values)

    def average(self) -> float:
        if not self.values:
            raise InsufficientHistory("Cannot average an empty candle window")
        return float(np.mean(self.values))


class CandleWindow:
    """A contiguous chronological window ending at one candle."""

    def __init__(self, candles: tuple["Candle", ...]):
        self.candles = candles

    def __getitem__(self, index: int) -> "Candle":
        return self.candles[index]

    def all(self, predicate: LambdaValue) -> bool:
        return all(bool(predicate(candle)) for candle in self.candles)

    def any(self, predicate: LambdaValue) -> bool:
        return any(bool(predicate(candle)) for candle in self.candles)

    def count(self, predicate: LambdaValue) -> int:
        return sum(1 for candle in self.candles if bool(predicate(candle)))

    @property
    def high(self) -> ValueSequence:
        return ValueSequence(candle.high for candle in self.candles)

    @property
    def low(self) -> ValueSequence:
        return ValueSequence(candle.low for candle in self.candles)

    @property
    def close(self) -> ValueSequence:
        return ValueSequence(candle.close for candle in self.candles)

    @property
    def volume(self) -> ValueSequence:
        return ValueSequence(candle.volume for candle in self.candles)


class IndicatorValue(float):
    """A numeric indicator value anchored to one focal candle.

    EMA and SMA values also retain their focal candle so strategies can express
    visual relationships such as ``candle.ema(20).body_intersects`` directly.
    """

    _slope: float
    _candle: "Candle | None"
    _history: pd.Series | None
    _index: int | None
    _indicator_name: str | None
    _period: int | None

    def __new__(
        cls,
        value: float,
        slope: float,
        candle: "Candle | None" = None,
        *,
        history: pd.Series | None = None,
        index: int | None = None,
        indicator_name: str | None = None,
        period: int | None = None,
    ):
        instance = float.__new__(cls, value)
        instance._slope = slope
        instance._candle = candle
        instance._history = history
        instance._index = index
        instance._indicator_name = indicator_name
        instance._period = period
        return instance

    def _price_source(self, source: str) -> "IndicatorValue":
        if self._candle is None or self._indicator_name not in {"ema", "sma"}:
            raise DSLXEvaluationError("Price source selectors require EMA or SMA")
        return self._candle.series.indicator(
            self._indicator_name, self._candle.index, source, self._period
        )

    @property
    def open(self) -> "IndicatorValue":
        return self._price_source("open")

    @property
    def high(self) -> "IndicatorValue":
        return self._price_source("high")

    @property
    def low(self) -> "IndicatorValue":
        return self._price_source("low")

    @property
    def close(self) -> "IndicatorValue":
        return self._price_source("close")

    @property
    def slope(self) -> float:
        """One-finalized-candle change in this indicator value."""
        return self._slope

    def _within(
        self,
        lower: float,
        upper: float,
        *,
        include_lower: bool = True,
        include_upper: bool = True,
    ) -> bool:
        if self._candle is None:
            raise DSLXEvaluationError(
                "Candle-region predicates require a candle indicator"
            )
        value = float(self)
        lower_match = value >= lower if include_lower else value > lower
        upper_match = value <= upper if include_upper else value < upper
        return lower_match and upper_match

    @property
    def body_intersects(self) -> bool:
        """Whether the line intersects the inclusive open-to-close body."""
        candle = self._candle
        if candle is None:
            raise DSLXEvaluationError(
                "Candle-region predicates require a candle indicator"
            )
        return self._within(
            min(candle.open, candle.close), max(candle.open, candle.close)
        )

    @property
    def body_over(self) -> bool:
        """Whether the entire open-to-close body is strictly above the line."""
        candle = self._candle
        if candle is None:
            raise DSLXEvaluationError(
                "Candle-region predicates require a candle indicator"
            )
        return min(candle.open, candle.close) > float(self)

    @property
    def body_under(self) -> bool:
        """Whether the entire open-to-close body is strictly below the line."""
        candle = self._candle
        if candle is None:
            raise DSLXEvaluationError(
                "Candle-region predicates require a candle indicator"
            )
        return max(candle.open, candle.close) < float(self)

    @property
    def candle_over(self) -> bool:
        """Whether the entire candle, including its wicks, is above the line."""
        candle = self._candle
        if candle is None:
            raise DSLXEvaluationError(
                "Candle-region predicates require a candle indicator"
            )
        return candle.low > float(self)

    @property
    def candle_under(self) -> bool:
        """Whether the entire candle, including its wicks, is below the line."""
        candle = self._candle
        if candle is None:
            raise DSLXEvaluationError(
                "Candle-region predicates require a candle indicator"
            )
        return candle.high < float(self)

    @property
    def upper_wick_intersects(self) -> bool:
        """Whether the line intersects the upper wick above the candle body."""
        candle = self._candle
        if candle is None:
            raise DSLXEvaluationError(
                "Candle-region predicates require a candle indicator"
            )
        return self._within(
            max(candle.open, candle.close), candle.high, include_lower=False
        )

    @property
    def lower_wick_intersects(self) -> bool:
        """Whether the line intersects the lower wick below the candle body."""
        candle = self._candle
        if candle is None:
            raise DSLXEvaluationError(
                "Candle-region predicates require a candle indicator"
            )
        return self._within(
            candle.low, min(candle.open, candle.close), include_upper=False
        )


@dataclass(frozen=True)
class StochRSIValue:
    """The smoothed K and D lines from one Stochastic RSI calculation."""

    k: IndicatorValue
    d: IndicatorValue


class EMABand:
    """A two-EMA channel anchored to one focal candle."""

    def __init__(
        self,
        candle: "Candle",
        first_source: str,
        first_period: int,
        second_source: str,
        second_period: int,
    ):
        self.candle = candle
        self.first_source = first_source
        self.first_period = first_period
        self.second_source = second_source
        self.second_period = second_period

    def _boundaries(self) -> tuple[float, float]:
        """Return ordered channel boundaries, independent of argument order."""
        first = float(
            self.candle.series.indicator(
                "ema", self.candle.index, self.first_source, self.first_period
            )
        )
        second = float(
            self.candle.series.indicator(
                "ema", self.candle.index, self.second_source, self.second_period
            )
        )
        return min(first, second), max(first, second)

    @property
    def body_within(self) -> bool:
        """Whether the focal candle's complete open-to-close body is in the band."""
        lower, upper = self._boundaries()
        body_low = min(self.candle.open, self.candle.close)
        body_high = max(self.candle.open, self.candle.close)
        return body_low >= lower and body_high <= upper

    @property
    def candle_within(self) -> bool:
        """Whether the focal candle, including both wicks, is in the band."""
        lower, upper = self._boundaries()
        return self.candle.low >= lower and self.candle.high <= upper


class CandleSeries:
    """Immutable chronological OHLCV data exposed to DSLX evaluation."""

    def __init__(self, frame: pd.DataFrame, *, style: str = "regular"):
        self.frame = frame.reset_index(drop=True).copy()
        if style not in {"regular", "heikin_ashi"}:
            raise DSLXEvaluationError(f"Unsupported candle style '{style}'")
        columns = {str(column).lower(): str(column) for column in self.frame.columns}
        self.columns = columns
        required = {"open", "high", "low", "close", "volume"}
        missing = required.difference(columns)
        if missing:
            raise DSLXEvaluationError(
                "Candle data is missing required columns: " + ", ".join(sorted(missing))
            )
        if style == "heikin_ashi":
            self._apply_heikin_ashi()
            self.columns = {
                str(column).lower(): str(column) for column in self.frame.columns
            }
        self._field_arrays = {
            field: pd.to_numeric(
                self.frame[self.columns[field]], errors="coerce"
            ).to_numpy(dtype=float)
            for field in required
        }
        self._source_series_cache: dict[str, pd.Series] = {}
        self._indicator_series_cache: dict[tuple[str, str, int], pd.Series] = {}
        self._stoch_rsi_series_cache: dict[
            tuple[int, int, int, int], tuple[pd.Series, pd.Series]
        ] = {}
        self._resistance_cache: dict[tuple[int, LevelDefinition], ResistanceLevel] = {}
        self._pivot_cache: dict[int, tuple[tuple[int, float], ...]] = {}

    def _apply_heikin_ashi(self) -> None:
        """Replace OHLC with the Heikin-Ashi candle series, preserving volume."""
        open_ = pd.to_numeric(self.frame[self.columns["open"]], errors="coerce")
        high = pd.to_numeric(self.frame[self.columns["high"]], errors="coerce")
        low = pd.to_numeric(self.frame[self.columns["low"]], errors="coerce")
        close = pd.to_numeric(self.frame[self.columns["close"]], errors="coerce")
        ha_close = (open_ + high + low + close) / 4
        # HA open follows y[t] = 0.5*y[t-1] + 0.5*ha_close[t-1].
        # ``ewm(adjust=False)`` evaluates that recurrence in compiled code and
        # avoids a Python-level row loop for every ticker in a large screen.
        ha_open_seed = ha_close.shift(1)
        if len(ha_open_seed):
            ha_open_seed.iloc[0] = (open_.iloc[0] + close.iloc[0]) / 2
        ha_open = ha_open_seed.ewm(alpha=0.5, adjust=False).mean()
        self.frame[self.columns["open"]] = ha_open
        self.frame[self.columns["close"]] = ha_close
        self.frame[self.columns["high"]] = pd.concat(
            [high, ha_open, ha_close], axis=1
        ).max(axis=1)
        self.frame[self.columns["low"]] = pd.concat(
            [low, ha_open, ha_close], axis=1
        ).min(axis=1)

    @property
    def last(self) -> "Candle":
        if self.frame.empty:
            raise InsufficientHistory("Candle series is empty")
        return Candle(self, len(self.frame) - 1)

    def candle_at(self, index: int) -> "Candle":
        if index < 0 or index >= len(self.frame):
            raise InsufficientHistory("Requested candle is outside available history")
        return Candle(self, index)

    def value(self, index: int, field: str) -> float:
        values = self._field_arrays.get(field.lower())
        if values is None:
            raise DSLXEvaluationError(f"Unknown candle field '{field}'")
        value = values[index]
        if np.isnan(value):
            raise InsufficientHistory(f"Candle field '{field}' is unavailable")
        return float(value)

    def _source_series(self, source: str) -> pd.Series:
        """Return one numeric OHLCV series, materialized once per ticker."""
        normalized = source.lower()
        cached = self._source_series_cache.get(normalized)
        if cached is None:
            cached = pd.Series(self._field_arrays[normalized], dtype=float)
            self._source_series_cache[normalized] = cached
        return cached

    def _indicator_series(self, name: str, source: str, period: int) -> pd.Series:
        """Calculate a rolling indicator once and reuse it at every endpoint."""
        key = (name, source, period)
        cached = self._indicator_series_cache.get(key)
        if cached is not None:
            return cached
        values = self._source_series(source)
        if name == "volume_ema":
            result = values.ewm(span=period, adjust=False, min_periods=period).mean()
        elif name == "ema":
            result = values.ewm(span=period, adjust=False, min_periods=period).mean()
        elif name == "sma":
            result = values.rolling(period, min_periods=period).mean()
        elif name == "rsi":
            delta = values.diff()
            gains = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False).mean()
            losses = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False).mean()
            relative_strength = gains / losses.replace(0, np.nan)
            result = 100 - (100 / (1 + relative_strength))
            # A series with gains but no losses is maximally overbought, not
            # unknown. Keep the all-flat case undefined.
            result = result.where(losses != 0, np.where(gains > 0, 100.0, np.nan))
        elif name == "atr":
            high = self._source_series("high")
            low = self._source_series("low")
            close = self._source_series("close")
            true_range = pd.concat(
                [high - low, (high - close.shift()).abs(), (low - close.shift()).abs()],
                axis=1,
            ).max(axis=1)
            result = true_range.ewm(
                alpha=1 / period, adjust=False, min_periods=period
            ).mean()
        else:
            raise DSLXEvaluationError(f"Unsupported indicator '{name}'")
        self._indicator_series_cache[key] = result
        return result

    def indicator(self, name: str, index: int, *args: object) -> IndicatorValue:
        if not args or not isinstance(args[-1], int) or args[-1] <= 0:
            raise DSLXEvaluationError(f"{name} requires a positive integer period")
        period = int(args[-1])
        source = "close"
        if name in {"ema", "sma"} and len(args) == 2:
            source = str(args[0]).lower()
        elif len(args) != 1:
            raise DSLXEvaluationError(f"Invalid arguments for {name}")
        if index + 1 < period:
            raise InsufficientHistory(f"{name}({period}) needs {period} candles")
        if name == "volume_ema":
            source = "volume"
        result = self._indicator_series(name, source, period)
        value = result.iloc[index]
        if pd.isna(value):
            raise InsufficientHistory(f"{name}({period}) is unavailable at this candle")
        prior = result.iloc[index - 1] if index else np.nan
        slope = float(value - prior) if pd.notna(prior) else 0.0
        candle = Candle(self, index) if name in {"ema", "sma"} else None
        return IndicatorValue(
            float(value),
            slope,
            candle,
            history=result,
            index=index,
            indicator_name=name,
            period=period,
        )

    def stoch_rsi(self, index: int, *args: object) -> StochRSIValue:
        """Return Stochastic RSI K/D at one candle using standard smoothing."""
        if len(args) == 1:
            periods: tuple[object, ...] = (args[0], args[0], 3, 3)
        elif len(args) == 4:
            periods = args
        else:
            raise DSLXEvaluationError(
                "stoch_rsi requires (period) or "
                "(rsi_period, stoch_period, k_period, d_period)"
            )
        if any(not isinstance(period, int) or period <= 0 for period in periods):
            raise DSLXEvaluationError("stoch_rsi periods must be positive integers")
        key = cast(tuple[int, int, int, int], periods)
        cached = self._stoch_rsi_series_cache.get(key)
        if cached is None:
            rsi = self._indicator_series("rsi", "close", key[0])
            rsi_low = rsi.rolling(key[1], min_periods=key[1]).min()
            rsi_high = rsi.rolling(key[1], min_periods=key[1]).max()
            raw = 100.0 * (rsi - rsi_low) / (rsi_high - rsi_low).replace(0, np.nan)
            k_line = raw.rolling(key[2], min_periods=key[2]).mean().clip(0, 100)
            d_line = k_line.rolling(key[3], min_periods=key[3]).mean().clip(0, 100)
            cached = (k_line, d_line)
            self._stoch_rsi_series_cache[key] = cached

        values: list[IndicatorValue] = []
        for label, line in zip(("K", "D"), cached):
            value = line.iloc[index]
            if pd.isna(value):
                raise InsufficientHistory(
                    f"stoch_rsi({', '.join(str(period) for period in key)}) "
                    f"{label} is unavailable at this candle"
                )
            prior = line.iloc[index - 1] if index else np.nan
            slope = float(value - prior) if pd.notna(prior) else 0.0
            values.append(
                IndicatorValue(float(value), slope, history=line, index=index)
            )
        return StochRSIValue(k=values[0], d=values[1])

    def resistance(self, index: int, definition: LevelDefinition) -> "ResistanceLevel":
        """Return the nearest causal, confirmed resistance above one candle."""
        key = (index, definition)
        cached = self._resistance_cache.get(key)
        if cached is not None:
            return cached
        available = min(index + 1, definition.lookback)
        minimum_history = min(definition.lookback, 252)
        history_complete = available >= minimum_history
        atr = float(self.indicator("atr", index, 14))
        tolerance = atr * definition.zone_width_atr
        start = max(0, index - definition.lookback + 1)
        last_confirmable = index - definition.pivot_span
        highs = self._field_arrays["high"]
        lows = self._field_arrays["low"]
        closes = self._field_arrays["close"]
        all_pivots = self._pivot_cache.get(definition.pivot_span)
        if all_pivots is None:
            detected: list[tuple[int, float]] = []
            span = definition.pivot_span
            for pivot_index in range(span, len(self.frame) - span):
                high = highs[pivot_index]
                low = lows[pivot_index]
                if np.isfinite(high) and high > max(
                    float(np.max(highs[pivot_index - span : pivot_index])),
                    float(np.max(highs[pivot_index + 1 : pivot_index + span + 1])),
                ):
                    detected.append((pivot_index, float(high)))
                if np.isfinite(low) and low < min(
                    float(np.min(lows[pivot_index - span : pivot_index])),
                    float(np.min(lows[pivot_index + 1 : pivot_index + span + 1])),
                ):
                    detected.append((pivot_index, float(low)))
            all_pivots = tuple(sorted(detected))
            self._pivot_cache[definition.pivot_span] = all_pivots
        pivots = [
            pivot
            for pivot in all_pivots
            if start + definition.pivot_span <= pivot[0] <= last_confirmable
        ]

        clusters: list[dict[str, object]] = []
        for pivot in pivots:
            candidates: list[tuple[float, dict[str, object]]] = []
            for candidate in clusters:
                center = cast(float, candidate["price_sum"]) / cast(
                    int, candidate["count"]
                )
                distance = abs(pivot[1] - center)
                if distance <= tolerance:
                    candidates.append((distance, candidate))
            cluster = (
                min(candidates, key=lambda item: item[0])[1] if candidates else None
            )
            if cluster is None:
                clusters.append(
                    {
                        "price_sum": pivot[1],
                        "count": 1,
                        "interactions": [pivot],
                    }
                )
                continue
            interactions = cast(list[tuple[int, float]], cluster["interactions"])
            if pivot[0] - interactions[-1][0] >= definition.min_separation:
                interactions.append(pivot)
                cluster["price_sum"] = cast(float, cluster["price_sum"]) + pivot[1]
                cluster["count"] = cast(int, cluster["count"]) + 1

        entry_price = float(closes[index])
        active: list[tuple[float, float, list[tuple[int, float]]]] = []
        invalidation_margin = atr * definition.invalidation_atr
        for cluster in clusters:
            interactions = cast(list[tuple[int, float]], cluster["interactions"])
            if len(interactions) < definition.min_touches:
                continue
            center = cast(float, cluster["price_sum"]) / cast(int, cluster["count"])
            lower = center - tolerance
            upper = center + tolerance
            if upper <= entry_price:
                continue
            consecutive = 0
            invalidated = False
            for close in closes[interactions[-1][0] + 1 : index + 1]:
                consecutive = (
                    consecutive + 1
                    if np.isfinite(close) and close > upper + invalidation_margin
                    else 0
                )
                if consecutive >= definition.invalidate_closes:
                    invalidated = True
                    break
            if not invalidated:
                active.append((lower, upper, interactions))
        nearest = min(active, key=lambda item: item[0]) if active else None
        result = ResistanceLevel(
            lower=(nearest[0] if nearest is not None else None),
            upper=(nearest[1] if nearest is not None else None),
            touches=(len(nearest[2]) if nearest is not None else 0),
            age_sessions=(index - nearest[2][-1][0] if nearest is not None else None),
            entry_price=entry_price,
            history_sessions=available,
            history_complete=history_complete,
        )
        self._resistance_cache[key] = result
        return result


class Candle:
    """One immutable finalized candle, with access only to earlier candles.

    Geometry is derived exclusively from this candle's OHLC values.  Therefore
    the same properties describe either regular or Heikin-Ashi candles: create
    the series with the corresponding OHLC values and the visual measurements
    follow naturally.
    """

    def __init__(self, series: CandleSeries, index: int):
        self.series = series
        self.index = index

    @property
    def open(self) -> float:
        return self.series.value(self.index, "open")

    @property
    def high(self) -> float:
        return self.series.value(self.index, "high")

    @property
    def low(self) -> float:
        return self.series.value(self.index, "low")

    @property
    def close(self) -> float:
        return self.series.value(self.index, "close")

    @property
    def volume(self) -> float:
        return self.series.value(self.index, "volume")

    @property
    def is_green(self) -> bool:
        return self.close > self.open

    @property
    def is_red(self) -> bool:
        return self.close < self.open

    @property
    def is_doji(self) -> bool:
        """Whether the candle has no real body (open equals close)."""
        return self.close == self.open

    @property
    def color(self) -> str:
        """The visible candle colour: ``green``, ``red``, or ``doji``."""
        if self.is_green:
            return "green"
        if self.is_red:
            return "red"
        return "doji"

    @property
    def total_length(self) -> float:
        """Full high-to-low length of the candle, including both wicks."""
        return self.high - self.low

    @property
    def range(self) -> float:
        """Alias for :attr:`total_length`."""
        return self.total_length

    @property
    def body_length(self) -> float:
        """Absolute real-body length, independent of candle colour."""
        return abs(self.close - self.open)

    @property
    def upper_wick_length(self) -> float:
        """Length from the top of the body to the high."""
        return self.high - max(self.open, self.close)

    @property
    def lower_wick_length(self) -> float:
        """Length from the low to the bottom of the body."""
        return min(self.open, self.close) - self.low

    @property
    def _wick_tolerance(self) -> float:
        """Price-relative threshold below which a wick is visually absent."""
        scale = max(abs(self.open), abs(self.high), abs(self.low), abs(self.close), 1.0)
        return scale * 1e-12

    @property
    def has_upper_wick(self) -> bool:
        """Whether the candle has a visually meaningful upper wick."""
        return self.upper_wick_length > self._wick_tolerance

    @property
    def has_lower_wick(self) -> bool:
        """Whether the candle has a visually meaningful lower wick."""
        return self.lower_wick_length > self._wick_tolerance

    @property
    def has_both_wicks(self) -> bool:
        """Whether the candle has both an upper and a lower wick."""
        return self.has_upper_wick and self.has_lower_wick

    @property
    def has_only_upper_wick(self) -> bool:
        """Whether the candle has an upper wick but no lower wick."""
        return self.has_upper_wick and not self.has_lower_wick

    @property
    def has_only_lower_wick(self) -> bool:
        """Whether the candle has a lower wick but no upper wick."""
        return self.has_lower_wick and not self.has_upper_wick

    @property
    def is_wickless(self) -> bool:
        """Whether the candle has neither an upper nor a lower wick."""
        return not self.has_upper_wick and not self.has_lower_wick

    def _proportion_of_total_length(self, length: float) -> float:
        """Return a visible part as a fraction of the full candle length."""
        total_length = self.total_length
        return length / total_length if total_length else 0.0

    @property
    def body_ratio(self) -> float:
        """Real-body length divided by the full high-to-low length."""
        return self._proportion_of_total_length(self.body_length)

    @property
    def upper_wick_ratio(self) -> float:
        """Upper-wick length divided by the full high-to-low length."""
        return self._proportion_of_total_length(self.upper_wick_length)

    @property
    def lower_wick_ratio(self) -> float:
        """Lower-wick length divided by the full high-to-low length."""
        return self._proportion_of_total_length(self.lower_wick_length)

    def previous(self, bars: int = 1) -> "Candle":
        if not isinstance(bars, int) or bars < 1:
            raise DSLXEvaluationError("previous() requires a positive integer")
        return self.series.candle_at(self.index - bars)

    def window(self, size: int) -> CandleWindow:
        if not isinstance(size, int) or size < 1:
            raise DSLXEvaluationError("window() requires a positive integer")
        start = self.index - size + 1
        if start < 0:
            raise InsufficientHistory(f"window({size}) needs {size} candles")
        return CandleWindow(
            tuple(self.series.candle_at(row) for row in range(start, self.index + 1))
        )

    def within_ema_band(self, period: int) -> bool:
        """Whether the entire candle fits inside its EMA low/high band.

        The lower boundary is ``ema("low", period)`` and the upper boundary
        is ``ema("high", period)``.  Both wicks are included, so a candle
        only matches when ``low >= lower`` and ``high <= upper``.
        """
        return EMABand(self, "high", period, "low", period).candle_within

    def ema(self, *args: object) -> IndicatorValue | EMABand:
        if len(args) == 3 and isinstance(args[0], str) and isinstance(args[1], str):
            period = args[2]
            if not isinstance(period, int) or period <= 0:
                raise DSLXEvaluationError("ema band requires a positive integer period")
            return EMABand(self, args[0].lower(), period, args[1].lower(), period)
        if len(args) == 4 and isinstance(args[0], str) and isinstance(args[2], str):
            first_period, second_period = args[1], args[3]
            if (
                not isinstance(first_period, int)
                or first_period <= 0
                or not isinstance(second_period, int)
                or second_period <= 0
            ):
                raise DSLXEvaluationError("ema band requires positive integer periods")
            return EMABand(
                self,
                args[0].lower(),
                first_period,
                args[2].lower(),
                second_period,
            )
        return self.series.indicator("ema", self.index, *args)

    def sma(self, *args: object) -> IndicatorValue:
        return self.series.indicator("sma", self.index, *args)

    def rsi(self, period: int) -> IndicatorValue:
        return self.series.indicator("rsi", self.index, period)

    def stoch_rsi(self, *args: object) -> StochRSIValue:
        return self.series.stoch_rsi(self.index, *args)

    def atr(self, period: int) -> IndicatorValue:
        return self.series.indicator("atr", self.index, period)

    @staticmethod
    def slope(value: IndicatorValue, window: int) -> float:
        """Normalized indicator change, in percent per finalized candle."""
        if isinstance(window, bool) or not isinstance(window, int) or window <= 0:
            raise DSLXEvaluationError("Slope window must be a positive integer")
        if (
            not isinstance(value, IndicatorValue)
            or value._history is None
            or value._index is None
        ):
            raise DSLXEvaluationError(
                "slope requires a scalar indicator, such as ema(200)"
            )
        prior_index = value._index - window
        if prior_index < 0:
            raise InsufficientHistory(
                f"Slope needs an indicator value {window} candles earlier"
            )
        result = normalized_slope(
            float(value), float(value._history.iloc[prior_index]), window
        )
        if not np.isfinite(result):
            raise InsufficientHistory(
                "Normalized slope is unavailable or has a zero denominator"
            )
        return result

    @staticmethod
    def trend(value: IndicatorValue, window: int) -> RegressionTrend:
        """Return a causal fitted trend over t-window through the focal candle."""
        if isinstance(window, bool) or not isinstance(window, int) or window <= 0:
            raise DSLXEvaluationError("Trend window must be a positive integer")
        if (
            not isinstance(value, IndicatorValue)
            or value._history is None
            or value._index is None
        ):
            raise DSLXEvaluationError(
                "trend requires a scalar indicator, such as ema(200)"
            )
        prior_index = value._index - window
        if prior_index < 0:
            raise InsufficientHistory(
                f"Trend needs an indicator value {window} candles earlier"
            )
        result = log_regression_trend(
            value._history.iloc[prior_index : value._index + 1].tolist()
        )
        if not np.isfinite(result.slope_pct) or not np.isfinite(result.r_squared):
            raise InsufficientHistory(
                "Regression trend is unavailable for this indicator window"
            )
        return result

    def volume_ema(self, period: int) -> IndicatorValue:
        return self.series.indicator("volume_ema", self.index, period)


@dataclass(frozen=True)
class Position:
    """The open long position available only while evaluating an exit rule."""

    entry_price: float
    sessions_held: int = 0


@dataclass(frozen=True)
class ResistanceLevel:
    """Nearest active resistance zone at one causal candle endpoint."""

    lower: float | None
    upper: float | None
    touches: int
    age_sessions: int | None
    entry_price: float
    history_sessions: int
    history_complete: bool

    @property
    def exists(self) -> bool:
        return self.lower is not None and self.upper is not None

    def blocks(self, target: float) -> bool:
        if not self.history_complete:
            raise InsufficientHistory(
                "Resistance needs at least one year of causal history"
            )
        return bool(self.exists and cast(float, self.lower) <= float(target))

    def clear_to(self, target: float, buffer: float = 0.0) -> bool:
        if buffer < 0:
            raise DSLXEvaluationError("Resistance buffer must be non-negative")
        if not self.history_complete:
            raise InsufficientHistory(
                "Resistance needs at least one year of causal history"
            )
        return not self.exists or cast(float, self.lower) > float(target) + buffer

    def headroom_pct(self, target: float) -> float:
        if not self.history_complete:
            raise InsufficientHistory(
                "Resistance needs at least one year of causal history"
            )
        if not self.exists:
            return float("inf")
        if target == 0:
            raise DSLXEvaluationError("Resistance target cannot be zero")
        return 100.0 * (cast(float, self.lower) / float(target) - 1.0)


class LambdaValue:
    """Callable closure created from a DSLX lambda node."""

    def __init__(self, expression: Lambda, environment: dict[str, object]):
        self.expression = expression
        self.environment = dict(environment)

    def __call__(self, value: object) -> object:
        scope = dict(self.environment)
        scope[self.expression.parameter] = value
        return _evaluate(self.expression.body, scope)


def _attribute(value: object, name: str) -> object:
    allowed = {
        Candle: {
            "open",
            "high",
            "low",
            "close",
            "volume",
            "is_green",
            "is_red",
            "is_doji",
            "color",
            "total_length",
            "range",
            "body_length",
            "upper_wick_length",
            "lower_wick_length",
            "has_upper_wick",
            "has_lower_wick",
            "has_both_wicks",
            "has_only_upper_wick",
            "has_only_lower_wick",
            "is_wickless",
            "body_ratio",
            "upper_wick_ratio",
            "lower_wick_ratio",
            "previous",
            "window",
            "within_ema_band",
            "ema",
            "sma",
            "rsi",
            "stoch_rsi",
            "atr",
            "volume_ema",
            "slope",
            "trend",
        },
        Position: {"entry_price", "sessions_held"},
        CandleWindow: {"all", "any", "count", "high", "low", "close", "volume"},
        ValueSequence: {"max", "min", "average"},
        IndicatorValue: {
            "open",
            "high",
            "low",
            "close",
            "slope",
            "body_intersects",
            "upper_wick_intersects",
            "lower_wick_intersects",
            "body_over",
            "body_under",
            "candle_over",
            "candle_under",
        },
        StochRSIValue: {"k", "d"},
        RegressionTrend: {"slope_pct", "r_squared"},
        EMABand: {"body_within", "candle_within"},
        ResistanceLevel: {
            "exists",
            "lower",
            "upper",
            "touches",
            "age_sessions",
            "history_sessions",
            "history_complete",
            "blocks",
            "clear_to",
            "headroom_pct",
        },
    }
    for value_type, names in allowed.items():
        if isinstance(value, value_type):
            if name not in names:
                raise DSLXEvaluationError(
                    f"'{name}' is not available on {value_type.__name__}"
                )
            return getattr(value, name)
    raise DSLXEvaluationError(f"Cannot access '{name}' on this value")


def _evaluate(expression: object, environment: dict[str, object]) -> object:
    if isinstance(expression, Literal):
        return expression.value
    if isinstance(expression, Name):
        if expression.value not in environment:
            raise DSLXEvaluationError(f"Unknown name '{expression.value}'")
        return environment[expression.value]
    if isinstance(expression, Attribute):
        return _attribute(_evaluate(expression.target, environment), expression.name)
    if isinstance(expression, Call):
        target = _evaluate(expression.target, environment)
        if not callable(target):
            raise DSLXEvaluationError("Only approved DSLX methods can be called")
        if target is Candle.slope:
            if len(expression.args) != 2:
                raise DSLXEvaluationError("slope requires (numeric expression, period)")
            window = _evaluate(expression.args[1], environment)
            if isinstance(window, bool) or not isinstance(window, int) or window <= 0:
                raise DSLXEvaluationError("Slope window must be a positive integer")
            current = _evaluate(expression.args[0], environment)
            previous = _evaluate(
                expression.args[0],
                _shift_candle_environment(environment, window, expression.args[0]),
            )
            if any(
                isinstance(value, bool) or not isinstance(value, (int, float))
                for value in (current, previous)
            ):
                raise DSLXEvaluationError("slope requires a numeric expression")
            result = normalized_slope(
                float(cast(Any, current)), float(cast(Any, previous)), window
            )
            if not np.isfinite(result):
                raise InsufficientHistory(
                    "Normalized slope is unavailable or has a zero denominator"
                )
            return result
        return target(
            *[_evaluate(argument, environment) for argument in expression.args]
        )
    if isinstance(expression, Lambda):
        return LambdaValue(expression, environment)
    if isinstance(expression, Unary):
        value = _evaluate(expression.value, environment)
        if expression.operator == "not":
            return not bool(value)
        numeric_value = cast(Any, value)
        return -numeric_value if expression.operator == "-" else +numeric_value
    if isinstance(expression, Binary):
        left = _evaluate(expression.left, environment)
        if expression.operator == "and":
            return bool(left) and bool(_evaluate(expression.right, environment))
        if expression.operator == "or":
            return bool(left) or bool(_evaluate(expression.right, environment))
        right = _evaluate(expression.right, environment)
        left_value = cast(Any, left)
        right_value = cast(Any, right)
        operations = {
            "+": lambda: left_value + right_value,
            "-": lambda: left_value - right_value,
            "*": lambda: left_value * right_value,
            "/": lambda: left_value / right_value,
            ">": lambda: left_value > right_value,
            ">=": lambda: left_value >= right_value,
            "<": lambda: left_value < right_value,
            "<=": lambda: left_value <= right_value,
            "==": lambda: left_value == right_value,
            "!=": lambda: left_value != right_value,
        }
        return operations[expression.operator]()
    raise DSLXEvaluationError("Unsupported DSLX syntax node")


def _implicit_candle_environment(candle: Candle) -> dict[str, object]:
    """Expose the safe Candle surface without requiring a repeated object prefix."""
    environment = {name: _attribute(candle, name) for name in _IMPLICIT_CANDLE_NAMES}
    environment["_focal_candle"] = candle
    return environment


def _candle_environment(
    strategy: Strategy,
    candle: Candle,
    *,
    level_names: set[str] | None = None,
) -> dict[str, object]:
    environment = _implicit_candle_environment(candle)
    environment.update(
        {
            definition.name: candle.series.resistance(candle.index, definition)
            for definition in strategy.level_definitions
            if level_names is None or definition.name in level_names
        }
    )
    return environment


def _shift_candle_environment(
    environment: dict[str, object], bars: int, expression: object
) -> dict[str, object]:
    """Rebase an expression's candle bindings while keeping constants fixed."""
    names = _expression_names(expression)
    if names.intersection(_IMPLICIT_CANDLE_NAMES):
        names.add("_focal_candle")
    shifted = {
        name: (
            value.previous(bars)
            if name in names and isinstance(value, Candle)
            else value
        )
        for name, value in environment.items()
    }
    focal = shifted.get("_focal_candle")
    if "_focal_candle" in names and isinstance(focal, Candle):
        shifted.update(_implicit_candle_environment(focal))
    return shifted


def _match_pattern(
    strategy: Strategy,
    members: tuple[str, ...],
    series: CandleSeries,
    endpoint: int,
    *,
    position: Position | None = None,
) -> tuple[bool, dict[str, object], tuple[tuple[str, Candle], ...]]:
    """Bind an ordered struct to consecutive candles ending at ``endpoint``."""
    if not members:
        return False, {}, ()
    first_index = endpoint - len(members) + 1
    if first_index < 0:
        raise InsufficientHistory(f"Pattern needs {len(members)} consecutive candles")
    definitions = {item.name: item for item in strategy.candle_definitions}
    pattern = tuple(
        (name, series.candle_at(first_index + offset))
        for offset, name in enumerate(members)
    )
    bindings: dict[str, object] = {
        name: candle for name, candle in pattern if name != _ANY_STRUCT_MEMBER
    }
    if position is not None:
        bindings["position"] = position
    for name, candle in pattern:
        environment = dict(bindings)
        if name == _ANY_STRUCT_MEMBER:
            continue
        condition = definitions[name].condition
        environment.update(
            _candle_environment(
                strategy,
                candle,
                level_names=_expression_names(condition),
            )
        )
        if not bool(_evaluate(condition, environment)):
            return False, environment, pattern
    final_environment = dict(bindings)
    final_environment.update(
        _candle_environment(
            strategy,
            pattern[-1][1],
            level_names=_expression_names(strategy.entry_price),
        )
    )
    return True, final_environment, pattern


def _entry_expression_text(expression: object) -> str:
    """Give a DSLX value a stable, readable export label."""
    if isinstance(expression, Literal):
        return repr(expression.value)
    if isinstance(expression, Name):
        return expression.value
    if isinstance(expression, Attribute):
        return f"{_entry_expression_text(expression.target)}.{expression.name}"
    if isinstance(expression, Call):
        args = ", ".join(_entry_expression_text(arg) for arg in expression.args)
        return f"{_entry_expression_text(expression.target)}({args})"
    if isinstance(expression, Unary):
        return f"{expression.operator} {_entry_expression_text(expression.value)}"
    if isinstance(expression, Binary):
        return (
            f"({_entry_expression_text(expression.left)} {expression.operator} "
            f"{_entry_expression_text(expression.right)})"
        )
    return type(expression).__name__


def _entry_value_expressions(expression: object) -> list[object]:
    """Collect operands and their component values from an entry predicate."""
    values: list[object] = []
    seen: set[str] = set()

    def visit(node: object) -> None:
        if isinstance(node, Literal):
            return
        if isinstance(node, Binary):
            if node.operator not in {"and", "or", ">", ">=", "<", "<=", "==", "!="}:
                add(node)
            visit(node.left)
            visit(node.right)
            return
        if isinstance(node, Unary):
            add(node)
            visit(node.value)
            return
        if isinstance(node, Call):
            add(node)
            visit(node.target)
            for argument in node.args:
                visit(argument)
            return
        if isinstance(node, Attribute):
            add(node)
            visit(node.target)
            return
        if isinstance(node, Name):
            if node.value in _IMPLICIT_CANDLE_NAMES and node.value not in {
                "previous",
                "window",
                "within_ema_band",
                "ema",
                "sma",
                "rsi",
                "stoch_rsi",
                "atr",
                "volume_ema",
                "slope",
                "trend",
            }:
                add(node)
            return
        if isinstance(node, Lambda):
            visit(node.body)

    def add(node: object) -> None:
        label = _entry_expression_text(node)
        if label not in seen:
            seen.add(label)
            values.append(node)

    visit(expression)
    return values


def _structured_take_profit_fill_price(
    strategy: Strategy, environment: dict[str, object]
) -> float | None:
    """Recognize a position-relative target in a matched exit candle predicate."""

    def matched_target(expression: object) -> float | None:
        if isinstance(expression, Binary) and expression.operator in {"and", "or"}:
            candidates = [
                target
                for branch in (expression.left, expression.right)
                if (target := matched_target(branch)) is not None
            ]
            return min(candidates) if candidates else None
        if not (
            isinstance(expression, Binary)
            and expression.operator in {">", ">="}
            and "position" in _expression_names(expression.right)
        ):
            return None
        try:
            observed = float(cast(Any, _evaluate(expression.left, environment)))
            target = float(cast(Any, _evaluate(expression.right, environment)))
        except (DSLXEvaluationError, TypeError, ValueError):
            return None
        if np.isfinite(target) and observed >= target:
            return target
        return None

    definitions = {item.name: item for item in strategy.candle_definitions}
    for name in reversed(strategy.exit_struct or ()):
        if name == _ANY_STRUCT_MEMBER:
            continue
        target = matched_target(definitions[name].condition)
        if target is not None:
            return target
    return None


class DSLXInterpreter:
    """Compile and evaluate one DSLX strategy against finalized candles."""

    def __init__(self, source: str):
        self.strategy = parse_strategy(source)
        self.universes: tuple[UniverseDefinition, ...] = ()

    @classmethod
    def from_program(cls, source: str) -> "DSLXInterpreter":
        """Build an entry evaluator from a complete saved DSLX program."""
        program = parse_program(source)
        if len(program.strategies) != 1:
            raise DSLXSyntaxError(
                "Research entry files must define exactly one DSLX strategy"
            )
        interpreter = cls.__new__(cls)
        interpreter.strategy = program.strategies[0]
        interpreter.universes = program.universes
        return interpreter

    def _historical_universe_mask(self, frame: pd.DataFrame) -> pd.Series:
        """Apply named-universe liquidity at each candle without future rows."""
        selected = pd.Series(True, index=frame.index)
        available = {"universe.selected": selected}
        if self.universes:
            columns = {str(column).lower(): column for column in frame.columns}
            close = pd.to_numeric(frame[columns["close"]], errors="coerce")
            volume = pd.to_numeric(frame[columns["volume"]], errors="coerce")
            turnover = (close * volume).replace([np.inf, -np.inf], np.nan)
        for definition in self.universes:
            source_mask = available.get(definition.source)
            if source_mask is None:
                raise DSLXEvaluationError(
                    f"Universe '{definition.source}' is unavailable"
                )
            mask = source_mask.copy()
            for clause in definition.liquidity:
                if clause.metric == "avg_turnover":
                    observed = turnover.rolling(
                        clause.sessions, min_periods=clause.sessions
                    ).mean()
                elif clause.metric == "median_turnover":
                    observed = turnover.rolling(
                        clause.sessions, min_periods=clause.sessions
                    ).median()
                else:
                    active = (volume > 0) & close.notna() & volume.notna()
                    observed = (
                        active.astype(float)
                        .rolling(clause.sessions, min_periods=clause.sessions)
                        .sum()
                    )
                comparisons = {
                    ">": observed > clause.value,
                    ">=": observed >= clause.value,
                    "<": observed < clause.value,
                    "<=": observed <= clause.value,
                    "==": observed == clause.value,
                    "!=": observed != clause.value,
                }
                mask &= observed.notna() & comparisons[clause.operator]
            available[f"universe.{definition.name}"] = mask
        result = available.get(self.strategy.source)
        if result is None:
            raise DSLXEvaluationError(
                f"Universe '{self.strategy.source}' is unavailable"
            )
        return result

    def matches_entry(self, frame: pd.DataFrame, endpoint: int | None = None) -> bool:
        series = CandleSeries(frame, style=self.strategy.candle_style)
        resolved_endpoint = len(series.frame) - 1 if endpoint is None else endpoint
        try:
            return _match_pattern(
                self.strategy,
                cast(tuple[str, ...], self.strategy.entry_struct),
                series,
                resolved_endpoint,
            )[0]
        except InsufficientHistory:
            return False

    def entry_endpoints(
        self,
        frame: pd.DataFrame,
        *,
        start_endpoint: int = 0,
    ) -> list[int]:
        """Find historical entry candles, ignoring the live scan directive.

        A single CandleSeries keeps Heikin-Ashi and indicator calculations shared
        across endpoints while every predicate sees only its focal candle or past.
        The complete entrystruct ends at each candidate d0, so earlier named
        candles are bound before a later candle's predicate is evaluated.
        """
        series = CandleSeries(frame, style=self.strategy.candle_style)
        universe_mask = self._historical_universe_mask(frame)
        entry_struct = cast(tuple[str, ...], self.strategy.entry_struct)
        matches: list[int] = []
        for endpoint in range(max(0, start_endpoint), len(series.frame)):
            if not bool(universe_mask.iloc[endpoint]):
                continue
            try:
                matched, _environment, _pattern = _match_pattern(
                    self.strategy, entry_struct, series, endpoint
                )
            except InsufficientHistory:
                matched = False
            if matched:
                matches.append(endpoint)
        return matches

    def entry_observation_fields(self) -> list[tuple[str, str, str, object | None]]:
        """List values named by the complete entrystruct, in candle order."""
        definitions = {item.name: item for item in self.strategy.candle_definitions}
        fields: list[tuple[str, str, str, object | None]] = []
        used: set[str] = set()
        for member in cast(tuple[str, ...], self.strategy.entry_struct):
            date_column = f"entry_{member}_date"
            fields.append((date_column, f"{member}: date", member, None))
            if member == _ANY_STRUCT_MEMBER:
                continue
            for expression in _entry_value_expressions(definitions[member].condition):
                label = _entry_expression_text(expression)
                slug = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
                base = f"entry_{member}_{slug}"
                column = base
                suffix = 2
                while column in used:
                    column = f"{base}_{suffix}"
                    suffix += 1
                used.add(column)
                fields.append((column, f"{member}: {label}", member, expression))
            for observation in definitions[member].observations:
                base = f"entry_{member}_{observation.name}"
                column = base
                suffix = 2
                while column in used:
                    column = f"{base}_{suffix}"
                    suffix += 1
                used.add(column)
                fields.append(
                    (
                        column,
                        f"{member}: {observation.name}",
                        member,
                        observation.expression,
                    )
                )
        if self.strategy.entry_price is not None:
            fields.append(
                (
                    "entry_price_dslx",
                    f"entrystruct at {_entry_expression_text(self.strategy.entry_price)}",
                    cast(tuple[str, ...], self.strategy.entry_struct)[-1],
                    self.strategy.entry_price,
                )
            )
        return fields

    def entry_endpoints_with_observations(
        self, frame: pd.DataFrame, *, start_endpoint: int = 0
    ) -> tuple[list[int], dict[int, dict[str, object]]]:
        """Match entries and observe every referenced value at its bound candle."""
        series = CandleSeries(frame, style=self.strategy.candle_style)
        universe_mask = self._historical_universe_mask(frame)
        members = cast(tuple[str, ...], self.strategy.entry_struct)
        fields = self.entry_observation_fields()
        matches: list[int] = []
        observations: dict[int, dict[str, object]] = {}
        for endpoint in range(max(0, start_endpoint), len(series.frame)):
            if not bool(universe_mask.iloc[endpoint]):
                continue
            try:
                matched, final_environment, pattern = _match_pattern(
                    self.strategy, members, series, endpoint
                )
            except InsufficientHistory:
                continue
            if not matched:
                continue
            matches.append(endpoint)
            bindings: dict[str, object] = {
                name: candle for name, candle in pattern if name != _ANY_STRUCT_MEMBER
            }
            by_name = dict(pattern)
            row: dict[str, object] = {}
            for column, _label, member, expression in fields:
                candle = by_name[member]
                if expression is None:
                    row[column] = str(
                        pd.Timestamp(series.frame["date"].iloc[candle.index]).date()
                    )
                    continue
                environment = dict(bindings)
                environment.update(_candle_environment(self.strategy, candle))
                if expression is self.strategy.entry_price:
                    environment = final_environment
                try:
                    value = _evaluate(expression, environment)
                except (DSLXEvaluationError, TypeError, ValueError, ZeroDivisionError):
                    value = None
                if isinstance(value, (bool, np.bool_)):
                    row[column] = bool(value)
                elif isinstance(value, (int, float, np.number)):
                    numeric = float(value)
                    row[column] = round(numeric, 8) if np.isfinite(numeric) else None
                elif isinstance(value, str):
                    row[column] = value
                else:
                    row[column] = None
            observations[endpoint] = row
        return matches, observations

    def matches_exit(self, frame: pd.DataFrame, endpoint: int | None = None) -> bool:
        if not self.strategy.exit_struct:
            return False
        series = CandleSeries(frame, style=self.strategy.candle_style)
        resolved_endpoint = len(series.frame) - 1 if endpoint is None else endpoint
        try:
            return _match_pattern(
                self.strategy, self.strategy.exit_struct, series, resolved_endpoint
            )[0]
        except InsufficientHistory:
            return False

    def run(
        self,
        frames: dict[str, pd.DataFrame],
        *,
        cancel_check: Callable[[], None] | None = None,
        match_callback: Callable[[Match], None] | None = None,
        progress_callback: Callable[[str, int, int], None] | None = None,
    ) -> MatchList:
        """Evaluate this strategy over provided ticker frames and return matches."""
        matches: list[Match] = []
        total = len(frames)
        for completed, (ticker, frame) in enumerate(frames.items(), start=1):
            if cancel_check is not None:
                cancel_check()
            series = CandleSeries(frame, style=self.strategy.candle_style)
            if series.frame.empty:
                if progress_callback is not None:
                    progress_callback(str(ticker), completed, total)
                continue
            endpoints: Iterable[int]
            if self.strategy.scan == "latest":
                endpoints = (len(series.frame) - 1,)
            else:
                count = int(self.strategy.scan.split(":", 1)[1])
                endpoints = range(max(0, len(series.frame) - count), len(series.frame))
            for endpoint in endpoints:
                candle = series.candle_at(endpoint)
                try:
                    if self.strategy.entry_struct is None:
                        raise DSLXEvaluationError(
                            "A structural DSLX strategy requires an entry structure"
                        )
                    matched, _environment, pattern = _match_pattern(
                        self.strategy, self.strategy.entry_struct, series, endpoint
                    )
                except InsufficientHistory:
                    matched = False
                    pattern = ()
                if not matched:
                    continue
                timestamp = next(
                    (
                        series.frame.iloc[endpoint][column]
                        for column in ("date", "Date", "timestamp", "Timestamp")
                        if column in series.frame
                    ),
                    None,
                )
                match = Match(
                    self.strategy.name,
                    str(ticker),
                    candle,
                    len(series.frame) - 1 - endpoint,
                    timestamp,
                    pattern,
                )
                matches.append(match)
                if match_callback is not None:
                    match_callback(match)
            if progress_callback is not None:
                progress_callback(str(ticker), completed, total)
        return MatchList(matches)


def _liquidity_clause_matches(frame: pd.DataFrame, clause: LiquidityClause) -> bool:
    """Evaluate one universe-level liquidity clause from finalized OHLCV bars."""
    close_column = next((name for name in ("Close", "close") if name in frame), None)
    volume_column = next((name for name in ("Volume", "volume") if name in frame), None)
    if close_column is None or volume_column is None:
        return False
    close = pd.to_numeric(frame[close_column], errors="coerce").tail(clause.sessions)
    volume = pd.to_numeric(frame[volume_column], errors="coerce").tail(clause.sessions)
    if len(close) < clause.sessions or len(volume) < clause.sessions:
        return False
    turnover = (close * volume).replace([np.inf, -np.inf], np.nan)
    if clause.metric == "avg_turnover":
        observed = float(turnover.mean()) if turnover.notna().all() else float("nan")
    elif clause.metric == "median_turnover":
        observed = float(turnover.median()) if turnover.notna().all() else float("nan")
    else:
        observed = float(((volume > 0) & close.notna() & volume.notna()).sum())
    if not np.isfinite(observed):
        return False
    comparisons = {
        ">": observed > clause.value,
        ">=": observed >= clause.value,
        "<": observed < clause.value,
        "<=": observed <= clause.value,
        "==": observed == clause.value,
        "!=": observed != clause.value,
    }
    return comparisons[clause.operator]


def _filter_universe(
    frames: dict[str, pd.DataFrame],
    definition: UniverseDefinition,
    *,
    cancel_check: Callable[[], None] | None = None,
) -> dict[str, pd.DataFrame]:
    """Keep only instruments that meet every declared eligibility condition."""
    filtered: dict[str, pd.DataFrame] = {}
    for ticker, frame in frames.items():
        if cancel_check is not None:
            cancel_check()
        if all(
            _liquidity_clause_matches(frame, clause) for clause in definition.liquidity
        ):
            filtered[ticker] = frame
    return filtered


class DSLXProgramInterpreter:
    """Execute a parsed DSLX module against host-provided universes."""

    def __init__(self, source: str):
        self.program = parse_program(source)
        self.strategies = {
            strategy.name: strategy for strategy in self.program.strategies
        }
        self.last_run_stats: dict[str, int] = {}
        if len(self.strategies) != len(self.program.strategies):
            raise DSLXSyntaxError("Strategy names must be unique within a program")

    def run(
        self,
        *,
        selected: dict[str, pd.DataFrame],
        universes: dict[str, dict[str, pd.DataFrame]] | None = None,
        cancel_check: Callable[[], None] | None = None,
        match_callback: Callable[[Match], None] | None = None,
        progress_callback: Callable[[str, int, int], None] | None = None,
    ) -> dict[str, MatchList]:
        """Run program bindings; hosts render the lists named by ``show()``."""
        available_universes = dict(universes or {})
        available_universes["universe.selected"] = selected
        supplied_symbols = {
            str(ticker).upper()
            for frames in available_universes.values()
            for ticker in frames
        }
        liquidity_rejected_symbols: set[str] = set()
        evaluated_symbols: set[str] = set()
        visible_targets = set(self.program.shows)
        changed = True
        while changed:
            changed = False
            for target, left, right in self.program.merges:
                if target in visible_targets:
                    previous_size = len(visible_targets)
                    visible_targets.update((left, right))
                    changed = changed or len(visible_targets) != previous_size
        for definition in self.program.universes:
            source_frames = available_universes.get(definition.source)
            if source_frames is None:
                raise DSLXEvaluationError(
                    f"Universe '{definition.source}' required by '{definition.name}' is unavailable"
                )
            filtered_frames = _filter_universe(
                source_frames, definition, cancel_check=cancel_check
            )
            available_universes[f"universe.{definition.name}"] = filtered_frames
            if definition.liquidity:
                liquidity_rejected_symbols.update(
                    str(ticker).upper()
                    for ticker in source_frames.keys() - filtered_frames.keys()
                )
        values: dict[str, MatchList] = {}
        for target, strategy_name in self.program.runs:
            if cancel_check is not None:
                cancel_check()
            strategy = self.strategies.get(strategy_name)
            if strategy is None:
                raise DSLXEvaluationError(f"Unknown strategy '{strategy_name}'")
            frames = available_universes.get(strategy.source)
            if frames is None:
                raise DSLXEvaluationError(
                    f"Universe '{strategy.source}' is unavailable"
                )
            evaluated_symbols.update(str(ticker).upper() for ticker in frames)
            runner = object.__new__(DSLXInterpreter)
            runner.strategy = strategy
            values[target] = runner.run(
                frames,
                cancel_check=cancel_check,
                match_callback=(match_callback if target in visible_targets else None),
                progress_callback=progress_callback,
            )
        for target, left, right in self.program.merges:
            if left not in values or right not in values:
                raise DSLXEvaluationError(
                    "MatchList combination refers to an unknown list"
                )
            values[target] = values[left] + values[right]
        for name in self.program.shows:
            if name not in values:
                raise DSLXEvaluationError(f"Unknown MatchList '{name}'")
        self.last_run_stats = {
            "supplied_symbols": len(supplied_symbols),
            "liquidity_rejected_symbols": len(liquidity_rejected_symbols),
            "evaluated_symbols": len(evaluated_symbols),
        }
        return {name: values[name] for name in self.program.shows}


def backtest_signals(
    source: str, frame: pd.DataFrame, *, ticker: str = "BACKTEST"
) -> pd.DataFrame:
    """Evaluate one DSLX strategy across historical finalized candles.

    The returned frame contains entry/exit masks and an execution signal suitable
    for the existing trade simulator.  It deliberately evaluates each candle at
    its own endpoint, so no rule can read a later candle.
    """
    program = DSLXProgramInterpreter(source)
    if len(program.program.strategies) != 1:
        raise DSLXSyntaxError(
            "A DSLX backtest program must declare exactly one strategy"
        )
    strategy = program.program.strategies[0]
    available: dict[str, dict[str, pd.DataFrame]] = {
        "universe.selected": {ticker: frame},
    }
    for definition in program.program.universes:
        source_frames = available.get(definition.source)
        if source_frames is None:
            raise DSLXEvaluationError(
                f"Universe '{definition.source}' required by '{definition.name}' is unavailable"
            )
        available[f"universe.{definition.name}"] = _filter_universe(
            source_frames, definition
        )
    if ticker not in available.get(strategy.source, {}):
        result = frame.copy()
        result["entry_condition"] = False
        result["exit_condition"] = False
        result["signal"] = 0
        return result

    series = CandleSeries(frame, style=strategy.candle_style)
    entry_mask: list[bool] = []
    exit_mask: list[bool] = []
    signals: list[int] = []
    exit_fill_prices: list[float] = []
    entry_fill_prices: list[float] = []
    position: Position | None = None
    close_column = next((name for name in ("Close", "close") if name in frame), None)
    if close_column is None:
        raise DSLXEvaluationError(
            "Candle data is missing Close for position entry pricing"
        )
    raw_close = pd.to_numeric(frame[close_column], errors="coerce")
    for endpoint in range(len(frame)):
        candle = series.candle_at(endpoint)
        if position is not None:
            position = Position(
                position.entry_price, sessions_held=position.sessions_held + 1
            )
        entry_environment: dict[str, object] = {"candle": candle}
        try:
            entered, entry_environment, _entry_pattern = _match_pattern(
                strategy, cast(tuple[str, ...], strategy.entry_struct), series, endpoint
            )
        except InsufficientHistory:
            entered = False
        entry_mask.append(entered)

        exited = False
        exit_fill_price: float | None = None
        if position is not None:
            try:
                if strategy.exit_struct:
                    exited, exit_environment, _exit_pattern = _match_pattern(
                        strategy,
                        strategy.exit_struct,
                        series,
                        endpoint,
                        position=position,
                    )
                    if exited:
                        exit_fill_price = _structured_take_profit_fill_price(
                            strategy, exit_environment
                        )
            except InsufficientHistory:
                exited = False
        exit_mask.append(exited)
        exit_fill_prices.append(
            float(exit_fill_price) if exit_fill_price is not None else np.nan
        )

        # Keep signal order identical to the one-position trade simulator: an
        # open position exits first; a fresh entry is accepted only while flat.
        if position is not None and exited:
            position = None
            signals.append(-1)
            entry_fill_prices.append(np.nan)
        elif position is None and entered:
            price = raw_close.iloc[endpoint]
            if strategy.entry_price is not None:
                try:
                    price = float(
                        cast(Any, _evaluate(strategy.entry_price, entry_environment))
                    )
                except (DSLXEvaluationError, TypeError, ValueError):
                    price = np.nan
            if pd.notna(price):
                if float(price) <= 0:
                    raise DSLXEvaluationError("entry price must be positive")
                # The signal candle precedes the default next-open entry. On the
                # following market candle, sessions_held is therefore 1.
                position = Position(float(price), sessions_held=0)
                signals.append(1)
                entry_fill_prices.append(float(price))
            else:
                signals.append(0)
                entry_fill_prices.append(np.nan)
        else:
            signals.append(0)
            entry_fill_prices.append(np.nan)
    result = frame.copy()
    result["entry_condition"] = entry_mask
    result["exit_condition"] = exit_mask
    result["exit_fill_price"] = exit_fill_prices
    result["entry_fill_price"] = entry_fill_prices
    result["signal"] = signals
    return result
