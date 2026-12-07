# -*- coding: utf-8 -*-
# Part of ESFSM Stock. See LICENSE file for full copyright and licensing details.

from odoo import fields, models, tools

# Odoo-way rework, phase 0. One row per material line: the manually kept
# figures next to the sums of the done stock moves linked to the line.
#
# Direction of a move ("in warehouse" = under a warehouse's lot_stock_id):
#   UoM differs from the line's UoM     other     (quantity not comparable)
#   → customer                          used
#   customer →                          unused (lowers used)
#   warehouse → outside                 taken
#   outside → warehouse                 returned
#   warehouse → warehouse, type REV     taken     (old Реверс without technician)
#   warehouse → warehouse, REV-RET or
#       origin "… - Повратница - …"     returned  (old returns typed as INT)
#   anything else                       other     (reported, never summed)
_REPORT_QUERY = """
WITH loc AS (
    SELECT l.id, l.usage,
           EXISTS (SELECT 1
                     FROM stock_warehouse w
                     JOIN stock_location wl ON wl.id = w.lot_stock_id
                    WHERE l.parent_path LIKE wl.parent_path || '%') AS in_wh
      FROM stock_location l
),
mv AS (
    SELECT m.esfsm_material_line_id AS line_id,
           m.quantity AS qty,
           CASE
               WHEN m.product_uom <> jl.product_uom_id THEN 'other'
               WHEN ld.usage = 'customer' THEN 'used'
               WHEN ls.usage = 'customer' THEN 'unused'
               WHEN ls.in_wh AND NOT ld.in_wh THEN 'taken'
               WHEN ld.in_wh AND NOT ls.in_wh THEN 'returned'
               WHEN ls.in_wh AND ld.in_wh AND pt.sequence_code = 'REV' THEN 'taken'
               WHEN ls.in_wh AND ld.in_wh
                    AND (pt.sequence_code = 'REV-RET'
                         OR p.origin LIKE '% - Повратница - %') THEN 'returned'
               ELSE 'other'
           END AS direction
      FROM stock_move m
      JOIN esfsm_job_material jl ON jl.id = m.esfsm_material_line_id
      JOIN stock_picking p ON p.id = m.picking_id
      JOIN stock_picking_type pt ON pt.id = p.picking_type_id
      JOIN loc ls ON ls.id = m.location_id
      JOIN loc ld ON ld.id = m.location_dest_id
     WHERE m.state = 'done'
       AND m.esfsm_material_line_id IS NOT NULL
),
agg AS (
    SELECT line_id,
           COALESCE(sum(qty) FILTER (WHERE direction = 'taken'), 0) AS taken,
           COALESCE(sum(qty) FILTER (WHERE direction = 'used'), 0)
             - COALESCE(sum(qty) FILTER (WHERE direction = 'unused'), 0) AS used,
           COALESCE(sum(qty) FILTER (WHERE direction = 'returned'), 0) AS returned,
           count(*) AS move_count,
           count(*) FILTER (WHERE direction = 'other') AS other_move_count
      FROM mv
     GROUP BY line_id
)
SELECT l.id AS id,
       l.id AS material_id,
       l.job_id,
       l.product_id,
       l.product_uom_id,
       l.company_id,
       l.job_is_closed,
       COALESCE(l.taken_qty, 0) AS taken_qty,
       COALESCE(l.used_qty, 0) AS used_qty,
       COALESCE(l.returned_qty, 0) AS returned_qty,
       COALESCE(a.taken, 0) AS taken_moves,
       COALESCE(a.used, 0) AS used_moves,
       COALESCE(a.returned, 0) AS returned_moves,
       COALESCE(l.taken_qty, 0) - COALESCE(a.taken, 0) AS taken_diff,
       COALESCE(l.used_qty, 0) - COALESCE(a.used, 0) AS used_diff,
       COALESCE(l.returned_qty, 0) - COALESCE(a.returned, 0) AS returned_diff,
       COALESCE(a.move_count, 0) AS move_count,
       COALESCE(a.other_move_count, 0) AS other_move_count,
       CASE
           WHEN abs(COALESCE(l.taken_qty, 0) - COALESCE(a.taken, 0)) < 0.0005
            AND abs(COALESCE(l.used_qty, 0) - COALESCE(a.used, 0)) < 0.0005
            AND abs(COALESCE(l.returned_qty, 0) - COALESCE(a.returned, 0)) < 0.0005
               THEN 'match'
           WHEN a.line_id IS NULL THEN 'no_moves'
           ELSE 'diff'
       END AS state
  FROM esfsm_job_material l
  LEFT JOIN agg a ON a.line_id = l.id
"""


class EsfsmMaterialMoveReport(models.Model):
    _name = 'esfsm.material.move.report'
    _description = 'Материјал по налог: рачна книга наспроти движења'
    _auto = False
    _rec_name = 'material_id'
    _order = 'job_id desc, id'

    material_id = fields.Many2one('esfsm.job.material', string='Линија', readonly=True)
    job_id = fields.Many2one('esfsm.job', string='Налог', readonly=True)
    product_id = fields.Many2one('product.product', string='Производ', readonly=True)
    product_uom_id = fields.Many2one('uom.uom', string='ЕМ', readonly=True)
    company_id = fields.Many2one('res.company', string='Фирма', readonly=True)
    job_is_closed = fields.Boolean(string='Налогот е затворен', readonly=True)
    taken_qty = fields.Float(
        string='Земено (рачно)', digits='Product Unit of Measure', readonly=True)
    used_qty = fields.Float(
        string='Потрошено (рачно)', digits='Product Unit of Measure', readonly=True)
    returned_qty = fields.Float(
        string='Вратено (рачно)', digits='Product Unit of Measure', readonly=True)
    taken_moves = fields.Float(
        string='Земено (движења)', digits='Product Unit of Measure', readonly=True)
    used_moves = fields.Float(
        string='Потрошено (движења)', digits='Product Unit of Measure', readonly=True)
    returned_moves = fields.Float(
        string='Вратено (движења)', digits='Product Unit of Measure', readonly=True)
    taken_diff = fields.Float(
        string='Разлика земено', digits='Product Unit of Measure', readonly=True)
    used_diff = fields.Float(
        string='Разлика потрошено', digits='Product Unit of Measure', readonly=True)
    returned_diff = fields.Float(
        string='Разлика вратено', digits='Product Unit of Measure', readonly=True)
    move_count = fields.Integer(string='Движења', readonly=True)
    other_move_count = fields.Integer(string='Нераспоредени движења', readonly=True)
    state = fields.Selection([
        ('match', 'Се совпаѓа'),
        ('diff', 'Разлика'),
        ('no_moves', 'Без поврзани движења'),
    ], string='Состојба', readonly=True)

    def init(self):
        tools.drop_view_if_exists(self.env.cr, self._table)
        # No query parameters: the "%" of the LIKE patterns stays literal.
        self.env.cr.execute(
            'CREATE VIEW ' + self._table + ' AS (' + _REPORT_QUERY + ')')
