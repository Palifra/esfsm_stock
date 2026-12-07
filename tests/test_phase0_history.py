# -*- coding: utf-8 -*-
# Part of ESFSM Stock. See LICENSE file for full copyright and licensing details.

"""Фаза 0 — поврзување историја, резервни колони, извештај книга/движења.

Секој тест гради свој налог и производ со имиња ZZ_P0_*, за да не зависи од
вистинските редови во eskon_test.
"""

from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, tagged


class Phase0Common(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.warehouse = cls.env['stock.warehouse'].search(
            [('company_id', '=', cls.company.id)], limit=1)
        cls.stock_loc = cls.warehouse.lot_stock_id
        cls.partner = cls.env['res.partner'].create({'name': 'ZZ_P0_PARTNER'})

    def _product(self, name):
        product = self.env['product.product'].create({
            'name': name, 'type': 'consu', 'is_storable': True,
            'tracking': 'none', 'standard_price': 50.0,
        })
        self.env['stock.quant']._update_available_quantity(product, self.stock_loc, 100)
        return product

    def _job(self):
        emp = self.env['hr.employee'].create({'name': 'ZZ_P0 техничар'})
        return self.env['esfsm.job'].create({
            'name': '/', 'partner_id': self.partner.id, 'company_id': self.company.id,
            'scheduled_date_start': '2026-01-15 10:00:00',
            'employee_ids': [(6, 0, emp.ids)], 'material_responsible_id': emp.id,
        })

    def _material(self, job, product, planned=10):
        return self.env['esfsm.job.material'].create({
            'job_id': job.id, 'product_id': product.id,
            'product_uom_id': product.uom_id.id, 'planned_qty': planned,
            'price_unit': product.standard_price,
        })

    def _unlink_moves(self, moves):
        """Simulate history: moves from before June 2026 carry no line link."""
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE stock_move SET esfsm_material_line_id = NULL WHERE id IN %s",
            [tuple(moves.ids)])
        moves.invalidate_recordset(['esfsm_material_line_id'])


@tagged('post_install', '-at_install', 'esfsm_stock', 'esfsm_phase0')
class TestLinkHistory(Phase0Common):

    def test_unambiguous_move_is_linked(self):
        job = self._job()
        material = self._material(job, self._product('ZZ_P0_LINK'))
        move = material.apply_take(4).move_ids
        self._unlink_moves(move)
        self.assertFalse(move.esfsm_material_line_id)

        result = self.env['esfsm.job.material']._link_history_moves()

        self.assertEqual(move.esfsm_material_line_id, material)
        self.assertGreaterEqual(result['linked'], 1)

    def test_two_lines_same_product_stay_unlinked(self):
        job = self._job()
        product = self._product('ZZ_P0_AMBIG')
        first = self._material(job, product)
        self._material(job, product)
        move = first.apply_take(4).move_ids
        self._unlink_moves(move)

        self.env['esfsm.job.material']._link_history_moves()

        self.assertFalse(move.esfsm_material_line_id,
                         'two candidate lines: the link must not be guessed')

    def test_existing_link_is_kept(self):
        """A move already linked is never relinked, even when its own job has
        exactly one line of the product (an unambiguous candidate)."""
        product = self._product('ZZ_P0_KEEP')
        own = self._material(self._job(), product)
        other = self._material(self._job(), product)
        move = own.apply_take(3).move_ids
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE stock_move SET esfsm_material_line_id = %s WHERE id = %s",
            [other.id, move.id])
        move.invalidate_recordset(['esfsm_material_line_id'])

        self.env['esfsm.job.material']._link_history_moves()

        self.assertEqual(move.esfsm_material_line_id, other)

    def test_second_run_links_nothing(self):
        Material = self.env['esfsm.job.material']
        Material._link_history_moves()
        self.assertEqual(Material._link_history_moves()['linked'], 0)


@tagged('post_install', '-at_install', 'esfsm_stock', 'esfsm_phase0')
class TestLegacySnapshot(Phase0Common):

    def test_snapshot_copies_manual_quantities(self):
        job = self._job()
        material = self._material(job, self._product('ZZ_P0_SNAP'))
        material.apply_take(8)
        material.apply_consume(5)
        material.apply_return(1)
        # The whole test is one transaction: now() never moves, so an ORM
        # write would leave the same write_date. Age it first.
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE esfsm_job_material SET write_date = '2020-01-01 00:00:00' WHERE id = %s",
            [material.id])
        material.invalidate_recordset(['write_date'])
        before = material.write_date
        self.assertEqual(str(before), '2020-01-01 00:00:00')

        self.env['esfsm.job.material']._snapshot_legacy_quantities()
        material.invalidate_recordset(['write_date'])

        self.assertEqual(
            (material.taken_qty_legacy, material.used_qty_legacy, material.returned_qty_legacy),
            (8.0, 5.0, 1.0))
        self.assertTrue(material.legacy_snapshot_date)
        self.assertEqual(material.write_date, before, 'a snapshot is not a user edit')

    def test_snapshot_does_not_follow_later_changes(self):
        job = self._job()
        material = self._material(job, self._product('ZZ_P0_SNAP2'))
        material.apply_take(8)
        self.env['esfsm.job.material']._snapshot_legacy_quantities()

        material.apply_take(2)

        self.assertEqual(material.taken_qty, 10.0)
        self.assertEqual(material.taken_qty_legacy, 8.0)


@tagged('post_install', '-at_install', 'esfsm_stock', 'esfsm_phase0')
class TestMoveReport(Phase0Common):

    def _row(self, material):
        """The report is a SQL view: flush pending ORM writes before reading."""
        self.env.flush_all()
        Report = self.env['esfsm.material.move.report']
        Report.invalidate_model()
        return Report.browse(material.id)

    def test_full_cycle_matches(self):
        job = self._job()
        material = self._material(job, self._product('ZZ_P0_CYCLE'))
        material.apply_take(10)
        material.apply_consume(6)
        material.apply_return(3)

        row = self._row(material)

        self.assertEqual((row.taken_moves, row.used_moves, row.returned_moves),
                         (10.0, 6.0, 3.0))
        self.assertEqual((row.taken_diff, row.used_diff, row.returned_diff),
                         (0.0, 0.0, 0.0))
        self.assertEqual(row.state, 'match')
        self.assertEqual(row.move_count, 3)

    def test_manual_figure_without_move_is_a_difference(self):
        job = self._job()
        material = self._material(job, self._product('ZZ_P0_DIFF'))
        material.apply_take(10)
        material.with_context(skip_auto_picking=True, skip_qty_log=True).taken_qty = 12

        row = self._row(material)

        self.assertEqual(row.taken_moves, 10.0)
        self.assertEqual(row.taken_diff, 2.0)
        self.assertEqual(row.state, 'diff')

    def test_unlinked_history_shows_as_no_moves(self):
        job = self._job()
        material = self._material(job, self._product('ZZ_P0_NOMOVE'))
        move = material.apply_take(5).move_ids
        self._unlink_moves(move)

        self.assertEqual(self._row(material).state, 'no_moves')

        self.env['esfsm.job.material']._link_history_moves()
        self.assertEqual(self._row(material).state, 'match')

    def test_untouched_line_matches(self):
        job = self._job()
        material = self._material(job, self._product('ZZ_P0_ZERO'))
        row = self._row(material)
        self.assertEqual(row.state, 'match')
        self.assertEqual(row.move_count, 0)

    def test_warehouse_to_warehouse_reverse_counts_as_taken(self):
        """Old Реверс of a job without a technician: stock → stock, type REV."""
        job = self._job()
        material = self._material(job, self._product('ZZ_P0_SELF'))
        move = material.apply_take(7).move_ids
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE stock_move SET location_dest_id = location_id WHERE id = %s",
            [move.id])

        row = self._row(material)
        self.assertEqual(row.taken_moves, 7.0)
        self.assertEqual(row.other_move_count, 0)

    def test_old_internal_return_counts_as_returned(self):
        """Before M-INT-3 returns were typed as plain internal transfers; the
        origin "<job> - Повратница - <technician>" identifies them."""
        job = self._job()
        material = self._material(job, self._product('ZZ_P0_OLDRET'))
        material.apply_take(7)
        picking = material.apply_return(2)
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE stock_move SET location_id = location_dest_id WHERE picking_id = %s",
            [picking.id])
        self.env.cr.execute(
            "UPDATE stock_picking SET picking_type_id = %s WHERE id = %s",
            [self.warehouse.int_type_id.id, picking.id])

        row = self._row(material)
        self.assertEqual(row.returned_moves, 2.0)
        self.assertEqual(row.state, 'match')

    def test_move_back_from_customer_lowers_used(self):
        """customer → anywhere is "unused": it is subtracted from used."""
        job = self._job()
        material = self._material(job, self._product('ZZ_P0_UNUSED'))
        material.apply_take(10)
        material.apply_consume(6)
        back = material.apply_consume(2).move_ids
        self.env.flush_all()
        # Postgres evaluates every right-hand side on the old row: a swap.
        self.env.cr.execute(
            "UPDATE stock_move SET location_id = location_dest_id,"
            " location_dest_id = location_id WHERE id = %s", [back.id])

        row = self._row(material)
        self.assertEqual(row.used_moves, 4.0)
        self.assertEqual(row.other_move_count, 0)
        self.assertEqual(row.move_count, 3)

    def test_move_outside_warehouse_is_other(self):
        """Both ends outside the warehouse and none a customer: reported in
        other_move_count, never summed."""
        job = self._job()
        material = self._material(job, self._product('ZZ_P0_OTHER'))
        move = material.apply_take(5).move_ids
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE stock_move SET location_id = location_dest_id WHERE id = %s",
            [move.id])

        row = self._row(material)
        self.assertEqual((row.taken_moves, row.used_moves, row.returned_moves),
                         (0.0, 0.0, 0.0))
        self.assertEqual(row.move_count, 1)
        self.assertEqual(row.other_move_count, 1)

    def test_warehouse_to_warehouse_return_type_counts_as_returned(self):
        """stock → stock under the Повратница type (REV-RET) is a return, also
        without the "Повратница" origin."""
        job = self._job()
        material = self._material(job, self._product('ZZ_P0_REVRET'))
        material.apply_take(7)
        picking = material.apply_return(2)
        self.assertEqual(picking.picking_type_id.sequence_code, 'REV-RET')
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE stock_move SET location_id = location_dest_id WHERE picking_id = %s",
            [picking.id])
        self.env.cr.execute(
            "UPDATE stock_picking SET origin = 'ZZ_P0' WHERE id = %s", [picking.id])

        row = self._row(material)
        self.assertEqual(row.returned_moves, 2.0)
        self.assertEqual(row.other_move_count, 0)

    def test_move_in_other_uom_is_other(self):
        """m.quantity is in the move's UoM: a move whose UoM differs from the
        line's cannot be summed with it."""
        job = self._job()
        product = self._product('ZZ_P0_UOM')
        material = self._material(job, product)
        move = material.apply_take(10).move_ids
        dozen = self.env.ref('uom.product_uom_dozen')
        self.assertEqual(dozen.category_id, product.uom_id.category_id)
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE stock_move SET product_uom = %s WHERE id = %s",
            [dozen.id, move.id])

        row = self._row(material)
        self.assertEqual(row.taken_moves, 0.0)
        self.assertEqual(row.other_move_count, 1)
        self.assertEqual(row.state, 'diff')

    def test_quantities_use_uom_precision(self):
        Report = self.env['esfsm.material.move.report']
        for name in ('taken_qty', 'used_qty', 'returned_qty',
                     'taken_moves', 'used_moves', 'returned_moves',
                     'taken_diff', 'used_diff', 'returned_diff'):
            self.assertEqual(Report._fields[name]._digits, 'Product Unit of Measure', name)

    def _user(self, login, groups):
        return self.env['res.users'].with_context(no_reset_password=True).create({
            'name': login, 'login': login,
            'company_id': self.company.id,
            'company_ids': [(6, 0, self.company.ids)],
            'groups_id': [(6, 0, [self.env.ref(g).id for g in groups])],
        })

    def test_stock_manager_reads_plain_user_does_not(self):
        material = self._material(self._job(), self._product('ZZ_P0_ACL'))
        row = self._row(material)
        manager = self._user('zz_p0_stock_mgr',
                             ['base.group_user', 'stock.group_stock_manager'])
        plain = self._user('zz_p0_plain', ['base.group_user'])

        self.assertEqual(row.with_user(manager).state, 'match')
        with self.assertRaises(AccessError):
            row.with_user(plain).read(['state'])

    def test_other_company_rows_are_hidden(self):
        material = self._material(self._job(), self._product('ZZ_P0_MC'))
        other_company = self.env['res.company'].create({'name': 'ZZ_P0 друга фирма'})
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE esfsm_job_material SET company_id = %s WHERE id = %s",
            [other_company.id, material.id])
        self._row(material)
        manager = self._user('zz_p0_stock_mgr_mc',
                             ['base.group_user', 'stock.group_stock_manager'])

        Report = self.env['esfsm.material.move.report'].with_user(manager)
        self.assertFalse(Report.search([('id', '=', material.id)]))

    def test_menu_actions_load(self):
        report = self.env.ref('esfsm_stock.esfsm_material_move_report_action')
        self.assertEqual(report.res_model, 'esfsm.material.move.report')
        self.env['esfsm.material.move.report'].get_view(view_type='list')
        self.env['esfsm.material.move.report'].get_view(view_type='search')
        unlinked = self.env.ref('esfsm_stock.esfsm_unlinked_job_moves_action')
        self.assertEqual(unlinked.res_model, 'stock.move')
