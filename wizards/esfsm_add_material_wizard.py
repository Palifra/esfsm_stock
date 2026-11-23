# -*- coding: utf-8 -*-
# Part of ESFSM Stock. See LICENSE file for full copyright and licensing details.

from odoo import api, models, fields, _
from odoo.exceptions import ValidationError


class EsfsmAddMaterialWizard(models.TransientModel):
    _name = 'esfsm.add.material.wizard'
    _description = 'Wizard за додавање материјали'

    job_id = fields.Many2one(
        'esfsm.job',
        string='Работа',
        required=True,
        readonly=True,
        help='Работа на која и се додаваат материјали'
    )
    line_ids = fields.One2many(
        'esfsm.add.material.wizard.line',
        'wizard_id',
        string='Линии',
        help='Материјали за додавање'
    )

    @api.model
    def default_get(self, fields_list):
        """Pre-fill job_id from context"""
        res = super().default_get(fields_list)

        job_id = self.env.context.get('active_id')
        if job_id:
            res['job_id'] = job_id

        return res

    def action_confirm(self):
        """Create material lines and supply picking using Реверс type"""
        self.ensure_one()

        if not self.line_ids:
            raise ValidationError(_('Нема материјали за додавање.'))

        job = self.job_id

        # Get responsible technician name (or first assigned, or 'Unknown')
        technician_name = (
            job.material_responsible_id.name if job.material_responsible_id
            else job.employee_ids[0].name if job.employee_ids
            else 'Непознат'
        )

        # Resolve the "Реверс" picking type (materials issued to employee) by
        # stable sequence_code, matched to the company's warehouse. Routes
        # through eskon_reverse's resolver, which raises if missing (no silent
        # fallback to a generic internal type).
        warehouse = self.env['stock.warehouse'].search([
            ('company_id', '=', job.company_id.id)
        ], limit=1)
        picking_type = self.env['stock.picking.type']._eskon_reverse_type(
            'reverse', warehouse, job.company_id,
        )

        # Get source from picking type defaults, destination from job
        source_location = picking_type.default_location_src_id or self.env.ref('stock.stock_location_stock')
        dest_location = job._get_source_location()
        self.env['esfsm.stock.picking.service']._check_reverse_has_recipient(
            job, source_location, dest_location)

        # Read feature flag once per wizard action
        per_lot = self.env['esfsm.job.material']._is_per_lot_enabled()

        # Validate stock availability before creating picking
        for line in self.line_ids:
            if line.qty <= 0:
                continue
            quants = self.env['stock.quant'].search([
                ('product_id', '=', line.product_id.id),
                ('location_id', 'child_of', source_location.id),
                ('quantity', '>', 0),
            ])
            available = sum(quants.mapped('quantity'))
            if line.qty > available:
                raise ValidationError(_(
                    'Нема доволно залиха за %s: потребно %.2f, достапно %.2f'
                ) % (line.product_id.name, line.qty, available))

        # Create picking with Реверс type and technician name
        picking = self.env['stock.picking'].create({
            'picking_type_id': picking_type.id,
            'location_id': source_location.id,
            'location_dest_id': dest_location.id,
            'esfsm_job_id': job.id,
            'origin': f"{job.name} - Реверс - {technician_name}",
        })

        # Create material lines and stock moves
        for line in self.line_ids:
            if line.qty <= 0:
                continue

            # Create or update material line on job
            # For lot-tracked products, match by product AND lot
            if line.lot_id:
                existing_material = job.material_ids.filtered(
                    lambda m: m.product_id == line.product_id and m.lot_id == line.lot_id
                )
            else:
                existing_material = job.material_ids.filtered(
                    lambda m: m.product_id == line.product_id and not m.lot_id
                )

            if existing_material:
                # Update existing line - add to both planned_qty and taken_qty
                material_ctx = existing_material[0].with_context(
                    skip_auto_picking=True,
                    skip_allocation_sum_check=True,
                )
                material_ctx.write({
                    'planned_qty': material_ctx.planned_qty + line.qty,
                    'taken_qty': material_ctx.taken_qty + line.qty,
                })
            else:
                # Create new material line with lot
                material_ctx = self.env['esfsm.job.material'].with_context(
                    skip_allocation_sum_check=True,
                ).create({
                    'job_id': job.id,
                    'product_id': line.product_id.id,
                    'product_uom_id': line.product_uom_id.id,
                    'price_unit': line.product_id.standard_price,
                    'planned_qty': line.qty,
                    'taken_qty': line.qty,
                    'lot_id': line.lot_id.id if line.lot_id else False,
                })
            # Phase 2 dual-write: explicit lot allocation (user-selected lot in Add wizard)
            material_ctx._sync_allocation_on_take_explicit(
                line.lot_id, line.qty, per_lot_enabled=per_lot,
            )

            # Create stock move
            move = self.env['stock.move'].create({
                'name': f"{job.name} - {line.product_id.name}",
                'product_id': line.product_id.id,
                'product_uom_qty': line.qty,
                'product_uom': line.product_uom_id.id,
                'picking_id': picking.id,
                'location_id': source_location.id,
                'location_dest_id': dest_location.id,
            })

            # For lot-tracked products, create move line with lot
            if line.lot_id:
                self.env['stock.move.line'].create({
                    'move_id': move.id,
                    'product_id': line.product_id.id,
                    'product_uom_id': line.product_uom_id.id,
                    'location_id': source_location.id,
                    'location_dest_id': dest_location.id,
                    'lot_id': line.lot_id.id,
                    'quantity': line.qty,
                    'picking_id': picking.id,
                })

        # Post message to job chatter
        job.message_post(
            body=_('Реверс издаден на %s: %d материјали - %s') % (technician_name, len(self.line_ids), picking.name)
        )

        # Return action to view created picking
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'stock.picking',
            'res_id': picking.id,
            'view_mode': 'form',
            'target': 'current',
        }


class EsfsmAddMaterialWizardLine(models.TransientModel):
    _name = 'esfsm.add.material.wizard.line'
    _description = 'Линија за додавање материјал'

    wizard_id = fields.Many2one(
        'esfsm.add.material.wizard',
        string='Wizard',
        required=True,
        ondelete='cascade'
    )
    product_id = fields.Many2one(
        'product.product',
        string='Производ',
        required=True,
        domain=[('type', 'in', ['consu', 'product'])]
    )
    product_uom_id = fields.Many2one(
        'uom.uom',
        string='Мерна единица',
        required=True
    )
    qty = fields.Float(
        string='Количина',
        digits='Product Unit of Measure',
        required=True,
        default=1.0
    )
    lot_id = fields.Many2one(
        'stock.lot',
        string='Лот/Сериски број',
        domain="[('product_id', '=', product_id)]",
        help='Лот или сериски број за производи со следење'
    )
    product_tracking = fields.Selection(
        related='product_id.tracking',
        string='Тип на следење',
        readonly=True
    )

    @api.onchange('product_id')
    def _onchange_product_id(self):
        """Auto-fill UoM from product and clear lot"""
        if self.product_id:
            self.product_uom_id = self.product_id.uom_id
            self.lot_id = False  # Reset lot when product changes

    @api.constrains('qty')
    def _check_qty(self):
        """Validate quantity is positive"""
        for line in self:
            if line.qty <= 0:
                raise ValidationError(_('Количината мора да биде поголема од 0.'))

    @api.constrains('lot_id', 'product_id')
    def _check_lot_required(self):
        """Validate lot is provided for tracked products"""
        for line in self:
            if line.product_id.tracking != 'none' and not line.lot_id:
                raise ValidationError(_(
                    'Лот/Сериски број е задолжителен за производот %s'
                ) % line.product_id.name)
