"""Pack genes by label width before requesting a layout from CFIZZ."""

from typing import List

from . import measurement_canvas


class GeneRows:
    def _prepare_gtf_layout(self, ax, region):
        """Pack visible genes using their genomic spans and rendered label widths."""
        genes_in_region = [
            g for g in self.interval_data
            if g['chrom'] == region.chrom and
               g['end'] > region.start and
               g['start'] < region.end
        ]
        if not genes_in_region:
            return [], 0

        # Greedily pack genes into non-overlapping rows.  The previous
        # implementation reset y_pos every seven genes and calculated ylim
        # from only the final group.  Text artists are not clipped by default,
        # so labels from earlier groups escaped the GTF axes into the Hi-C
        # panel.  Row assignment must follow genomic occupancy, not list index.
        row_scale = 2.3
        row_ends: List[float] = []
        prepared_genes = []
        renderer = measurement_canvas(ax.figure).get_renderer()
        axes_width_px = max(1.0, ax.get_window_extent(renderer).width)
        fontstyle = self.config.fontstyle if hasattr(self.config, 'fontstyle') else 'normal'

        for idx, gene in enumerate(genes_in_region):
            gene_name = self._get_preferred_gene_name(gene) if self.config.labels else f"gene_{idx}"
            start_rel = (gene['start'] - region.start) / (region.end - region.start)
            end_rel = (gene['end'] - region.start) / (region.end - region.start)
            visible_start = max(0.0, start_rel)
            visible_end = min(1.0, end_rel)

            label_width = 0.0
            if self.config.labels and gene_name:
                probe = ax.text(0, 0, gene_name, fontsize=self.config.fontsize, fontstyle=fontstyle)
                label_width = probe.get_window_extent(renderer).width / axes_width_px
                probe.remove()

            margin = 0.01
            place_left = bool(label_width and visible_end + margin + label_width > 0.99)
            if place_left:
                label_x = max(0.01, visible_start - margin)
                occupied_start = max(0.0, label_x - label_width)
                occupied_end = visible_end
                label_align = 'right'
            else:
                label_x = min(0.99, visible_end + margin)
                occupied_start = visible_start
                occupied_end = min(1.0, label_x + label_width)
                label_align = 'left'

            row_index = next(
                (row for row, previous_end in enumerate(row_ends) if occupied_start >= previous_end + 0.012),
                len(row_ends),
            )
            if row_index == len(row_ends):
                row_ends.append(occupied_end)
            else:
                row_ends[row_index] = occupied_end
            y_pos = row_index * row_scale
            prepared_genes.append((gene, gene_name, start_rel, end_rel, y_pos, label_x, label_align))

        return prepared_genes, len(row_ends)

    def required_height_cm(self, region, width_cm: float, minimum_cm: float = 1.0) -> float:
        """Reserve physical space for GTF rows without altering label font size."""
        if self.track_type != 'gtf':
            return minimum_cm
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure

        probe = Figure(figsize=(max(width_cm, 0.1) / 2.54, 1))
        ax = probe.add_axes([0, 0, 1, 1])
        FigureCanvasAgg(probe).draw()
        _, rows = self._prepare_gtf_layout(ax, region)
        if not rows:
            return minimum_cm
        label_height_cm = float(self.config.fontsize) * 2.54 / 72
        row_height_cm = max(0.32, label_height_cm * 1.45)
        return max(minimum_cm, 0.2 + rows * row_height_cm)

    def _plot_gtf(self, ax, region):
        """Draw GTF genes at their configured font size on packed rows."""
        prepared_genes, row_count = self._prepare_gtf_layout(ax, region)
        if not prepared_genes:
            return
        fontstyle = self.config.fontstyle if hasattr(self.config, 'fontstyle') else 'normal'
        row_scale = 2.3

        for gene, gene_name, start_rel, end_rel, y_pos, label_x, label_align in prepared_genes:

            # 基因高度 - 遵循pyGenomeTracks标准
            gene_height = 1.0
            half_height = gene_height / 2

            # 1. 绘制基因骨架线（backbone）
            # 遵循pyGenomeTracks: color_backbone, linewidth, zorder=-1
            ax.plot([start_rel, end_rel], [y_pos + half_height, y_pos + half_height],
                    color=self.config.color_backbone,
                    linewidth=self.config.line_width,
                    zorder=-1)

            # 2. 处理外显子和CDS
            # pyGenomeTracks使用_split_bed_to_blocks方法
            # 我们模拟这个过程，将exons分成coding和UTR区块
            blocks = self._split_gene_to_blocks(gene, region)

            if blocks:
                # 根据strand决定箭头方向
                if gene['strand'] == '-':
                    blocks = blocks[::-1]  # 反转顺序

                # 绘制最后一个块（可能带箭头）- 箭头在转录方向末端
                last_block = blocks.pop()
                self._draw_block_with_arrow(ax, last_block, y_pos, gene_height,
                                          gene['strand'], region_length=1.0)

                # 绘制剩余块（全部矩形）
                for block in blocks:
                    self._draw_block_rectangle(ax, block, y_pos, gene_height)

            # 3. 绘制基因标签 - 参考pyGenomeTracks，放在基因右侧
            if self.config.labels:
                gene_name = self._get_preferred_gene_name(gene)
                if gene_name:
                    # 标签放在基因右侧，垂直居中
                    # 参考pyGenomeTracks BedTrack.py:613-618的实现
                    ax.text(
                        label_x,
                        y_pos + half_height,  # 垂直居中
                        gene_name,
                        fontsize=self.config.fontsize,
                        va='center',
                        ha=label_align,
                        fontstyle=fontstyle,
                        clip_on=True,
                    )

        # 设置坐标轴 - 使用相对坐标
        ax.set_xlim(0, 1)
        highest_y = (row_count - 1) * row_scale
        ax.set_ylim(-0.5, highest_y + gene_height + 0.5)
