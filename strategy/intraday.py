from __future__ import annotations

import datetime
from typing import Any

from order.order import OrderRole, OrderState, OrderTicket
from strategy.base import BaseCustomStrategy, BaseCustomStrategyConfig


class ConsolidationAndBreakoutConfig(BaseCustomStrategyConfig, frozen=True):
    pass


class ConsolidationAndBreakout(BaseCustomStrategy):
    def _post_on_bar(self, event: Any) -> None:
        forced_close_scheduled = False
        try:
            # update signal
            self._signal_manager.update_signals(self._current_session_bars)

            # update mae and mfe
            self._order_ticket_manager.update_mae_mfe(self._current_session_bars)

            # Do not trigger position exits or new entries on warmup bars prior to mission start
            current_utc = self.clock.utc_now().replace(tzinfo=None)
            data_start_utc = self._data_start_datetime.replace(tzinfo=None)
            if current_utc < data_start_utc:
                return

            # position managing
            if self._position_evaluator.evaluate_forced_close_triggered():
                self.clock.set_time_alert(
                    name="forced_close",
                    alert_time=current_utc + datetime.timedelta(seconds=2),
                    callback=self._forced_close,
                )
                forced_close_scheduled = True
                return
            elif self._position_evaluator.evaluate_exit_signal_triggered():
                self.clock.set_time_alert(
                    name="exit_signal_close",
                    alert_time=current_utc + datetime.timedelta(seconds=2),
                    callback=self._forced_close,
                )
                forced_close_scheduled = True
                return

            # watchlist
            if not self._watchlist_manager.is_watchlist_ready:
                return
            self._signal_manager.register_entry_signal(
                self._watchlist_manager.watchlist,
                established_at=current_utc,
            )
            # select and rank candidates
            ranked_candidate = self._candidate_manager.rank_candidate()
            if len(ranked_candidate) == 0:
                return

            # pre order validation
            self._order_validator.pre_order_validate(ranked_candidate)
            pre_order_validation_result = (
                self._order_validator.pre_order_validation_result
            )
            final_candidates = [
                iid for iid, r in pre_order_validation_result.items() if all(r.values())
            ]
            if len(final_candidates) == 0:
                return

            # order compose
            self._order_composer.compose(final_candidates)

            # register
            for otg in self._order_composer.order_ticket_groups:
                self._order_ticket_manager.register_ticket(
                    client_order_id=otg.parent.order_client_order_id,
                    order_ticket=otg.parent,
                )
                self._order_ticket_manager.register_ticket(
                    client_order_id=otg.child.order_client_order_id,
                    order_ticket=otg.child,
                )

            # post order validation
            for ot in self._order_ticket_manager.get_tickets_with_specific_state(
                order_state=OrderState.CREATED
            ).values():
                if ot.order_role == OrderRole.PARENT:
                    self._order_validator.post_order_validate(ot)

            post_order_validation_result = (
                self._order_validator.post_order_validation_result
            )
            for otci, r in post_order_validation_result.items():
                if all(r.values()):
                    self._order_ticket_manager.update_on_post_validation_succeed(
                        otci, current_utc
                    )
                else:
                    self._order_ticket_manager.update_on_post_validation_failed(
                        otci, current_utc
                    )

            # submit orders
            for ot in self._order_ticket_manager.get_tickets().values():
                if (
                    ot.order_state == OrderState.VALIDATION_SUCCESSED
                    and ot.order_role == OrderRole.PARENT
                ):
                    self.submit_order(ot.order)
        finally:
            self._candidate_manager.reset()
            self._order_validator.reset()
            self._order_composer.reset()
            if not forced_close_scheduled:
                self._position_evaluator.reset()
            self._current_session_bars = []

    def _forced_close(self, event: Any) -> None:
        if self._position_evaluator.is_forced_close_triggered:
            open_order_instruments = {
                ot.instrument_id
                for ot in self._order_ticket_manager.get_tickets().values()
                if ot.order_state in (OrderState.SUBMITTED, OrderState.ACCEPTED)
                and ot.position_id is None
                and not ot.is_forced_close_order
            }
            for instrument_id in open_order_instruments:
                self.cancel_all_orders(instrument_id)

            ots: list[OrderTicket] = []
            for client_order_id in self._position_evaluator.client_order_ids:
                ticket = self._order_ticket_manager.get_ticket(client_order_id)
                if ticket is not None:
                    ots.append(ticket)
            if ots:
                fots = self._order_composer.compose_forced_close_order_ticket(ots)
                for fot in fots:
                    self._order_ticket_manager.register_ticket(
                        client_order_id=fot.order_client_order_id, order_ticket=fot
                    )
                    self.submit_order(fot.order)
        elif self._position_evaluator.is_exit_signal_triggered:
            cos = []
            ots = []
            for client_order_id in self._position_evaluator.client_order_ids:
                pot = self._order_ticket_manager.get_ticket(client_order_id)
                if pot is None:
                    continue
                if pot.order_child_order_id is not None:
                    child_ticket = self._order_ticket_manager.get_ticket(
                        pot.order_child_order_id
                    )
                    if child_ticket is not None:
                        cos.append(child_ticket.order)
                ots.append(pot)

            for co in cos:
                self.cancel_order(co)

            if ots:
                fots = self._order_composer.compose_forced_close_order_ticket(ots)
                for fot in fots:
                    self._order_ticket_manager.register_ticket(
                        client_order_id=fot.order_client_order_id, order_ticket=fot
                    )
                    self.submit_order(fot.order)

        self._position_evaluator.reset()
