"""3D 方向图页面：插值后的三维辐射曲面绘制与图片导出。"""

import numpy as np
from PySide6.QtWidgets import QButtonGroup, QWidget

from chart_utils import (
    auto_save_chart,
    chart_base_name,
    create_canvas,
    plot_colormap,
    show_export_feedback,
)
from data_processor import DataProcessor
from fast_combo import install_fast_combobox
from ui_analysis_3dpattern_interface import Ui_Analysis3DPatternInterface


class Analysis3DPatternInterface(QWidget, Ui_Analysis3DPatternInterface):
    def __init__(self, processor: DataProcessor, parent=None):
        super().__init__(parent=parent)
        self.setupUi(self)
        self.processor = processor
        # 频点列表可能很长：给下拉列表装上缓存与批量填充优化
        install_fast_combobox(self.freqComboBox)

        # 设置复选框互斥
        self.buttonGroup = QButtonGroup(self)
        self.buttonGroup.addButton(self.checkBoxHori)
        self.buttonGroup.addButton(self.checkBoxVert)
        self.buttonGroup.addButton(self.checkBoxTotal)
        self.buttonGroup.setExclusive(True)

        # 默认勾选 checkBoxTotal
        self.checkBoxTotal.setChecked(True)

        # Matplotlib 画布在首次绘制时才创建（启动阶段不导入 matplotlib）
        self.figure = None
        self.ax = None
        self.canvas = None

        self.colorbar = None

        # 初始状态下禁用绘制按钮
        self.plotButton.setEnabled(False)
        self.plotButton.clicked.connect(self.update_plot)

    def _ensure_canvas(self):
        """首次绘制时创建 3D 画布，避免启动阶段导入 matplotlib"""
        if self.canvas is None:
            self.figure, self.ax, self.canvas = create_canvas(
                self.chartContainer, projection="3d"
            )
        return self.canvas

    def refresh_comboboxes(self):
        """当文件加载后，更新下拉列表、极化选项并启用按钮"""
        if self.processor.freq is not None:
            self.freqComboBox.setItemsFast(self.processor.freq_labels)
            # 后台分块预建菜单，首次展开下拉时无需等待
            self.freqComboBox.prewarmMenu()
            # 启用绘制按钮
            self.plotButton.setEnabled(True)
        self.apply_polar_options()

    def apply_polar_options(self):
        """按文件中的 polar 标签禁用未测量的极化；单极化时总增益也不可用"""
        has_h = self.processor.has_polar("H")
        has_v = self.processor.has_polar("V")

        self.checkBoxHori.setEnabled(has_h)
        self.checkBoxVert.setEnabled(has_v)
        self.checkBoxTotal.setEnabled(self.processor.supports_total)
        self.checkBoxHori.setToolTip("" if has_h else "该文件未测量水平极化")
        self.checkBoxVert.setToolTip("" if has_v else "该文件未测量垂直极化")
        self.checkBoxTotal.setToolTip(
            ""
            if self.processor.supports_total
            else "该文件只测量了一种极化，无法计算总增益"
        )

        # 三个复选框互斥，始终选中一个有数据的选项
        if self.processor.supports_total:
            # 双极化：保持默认看总增益
            self.checkBoxTotal.setChecked(True)
        elif has_h:
            self.checkBoxHori.setChecked(True)
        else:
            self.checkBoxVert.setChecked(True)

    def update_plot(self):
        if self.processor.data_mea_amp is None:
            return

        freq_idx = self.freqComboBox.currentIndex()
        if freq_idx < 0:
            return

        self._ensure_canvas()
        self.figure.clear()
        self.ax = self.figure.add_subplot(111, projection="3d")

        try:
            self._plot_3d_pattern(freq_idx)
        except Exception as e:  # noqa: BLE001 绘图失败不应导致程序崩溃
            print(f"3D方向图绘制失败: {e}")
            show_export_feedback(
                self,
                error=e,
                title="3D方向图绘制失败",
            )
            self.canvas.draw()
            return

        # 按下“绘制图表”后自动导出图片
        if self.checkBoxHori.isChecked():
            series = "H"
        elif self.checkBoxVert.isChecked():
            series = "V"
        else:
            series = "Tot"
        freq = self.processor.freq[freq_idx]
        auto_save_chart(
            self,
            self.figure,
            chart_base_name(self.processor, f"3DPattern_{freq}MHz_{series}"),
        )

    def _plot_3d_pattern(self, freq_idx):
        """根据当前选中系列绘制 3D 方向图，数据不满足插值条件时抛出异常"""
        # 插值相关模块只在真正画图时才导入，避免拖慢程序启动
        from matplotlib.cm import ScalarMappable
        from matplotlib.colors import Normalize
        from scipy.interpolate import RectBivariateSpline

        # 极化层索引由文件中的 polar 标签决定，未测量的极化为 None
        amp = self.processor.data_mea_amp
        h_axis = self.processor.polar_index.get("H")
        v_axis = self.processor.polar_index.get("V")

        # 1. 获取原始数据 (theta是行, phi是列)
        if self.checkBoxHori.isChecked() and h_axis is not None:
            data = amp[0, h_axis, freq_idx, :, :]
            label = "RealizedGainHorizontal"
        elif self.checkBoxVert.isChecked() and v_axis is not None:
            data = amp[0, v_axis, freq_idx, :, :]
            label = "RealizedGainVertical"
        elif h_axis is not None and v_axis is not None:
            d_h = amp[0, h_axis, freq_idx, :, :]
            d_v = amp[0, v_axis, freq_idx, :, :]
            data = 10 * np.log10(10 ** (d_h / 10) + 10 ** (d_v / 10))
            label = "RealizedGainTotal"
        else:
            raise ValueError("该文件只测量了一种极化，无法计算总增益")

        # 2. 插值处理：创建密集的经纬度网格 (例如 1度一个点)
        theta_orig = self.processor.theta
        phi_orig = self.processor.phi

        if len(theta_orig) < 4 or len(phi_orig) < 4:
            # 双三次样条插值要求每个方向至少 4 个网格点
            raise ValueError(
                f"网格点数不足：theta={len(theta_orig)}, phi={len(phi_orig)}，"
                "3D 插值需要每个方向至少 4 个点"
            )

        # 定义新的高密度坐标
        theta_new = np.linspace(
            theta_orig.min(), theta_orig.max(), theta_orig.max() - theta_orig.min() + 1
        )
        phi_new = np.linspace(
            phi_orig.min(), phi_orig.max(), phi_orig.max() - phi_orig.min() + 1
        )

        # 执行双三次样条插值
        interp_spline = RectBivariateSpline(theta_orig, phi_orig, data)
        data_interp = interp_spline(theta_new, phi_new)

        # 3. 准备绘图网格
        phi_grid, theta_grid = np.meshgrid(np.radians(phi_new), np.radians(theta_new))

        # 4. 坐标转换 (使用插值后的数据)
        r = data_interp - np.min(data_interp)
        X = r * np.sin(theta_grid) * np.cos(phi_grid)
        Y = r * np.sin(theta_grid) * np.sin(phi_grid)
        Z = r * np.cos(theta_grid)

        # 5. 颜色映射（固定 managua 反转配色）
        norm = Normalize(vmin=np.min(data_interp), vmax=np.max(data_interp))
        mappable = ScalarMappable(norm=norm, cmap=plot_colormap())
        colors = mappable.to_rgba(data_interp)

        # 6. 绘图
        self.ax.plot_surface(
            X,
            Y,
            Z,
            facecolors=colors,
            antialiased=False,
            shade=True,
            edgecolor="none",
            rcount=80,
            ccount=80,
        )

        # 添加颜色条，展示数值对应关系
        self.colorbar = self.figure.colorbar(
            mappable, ax=self.ax, shrink=0.6, aspect=15, pad=0.1
        )
        self.colorbar.set_label("RealizedGain (dBi)")

        self.ax.set_title(
            f"3D Radiation Pattern ({label}) at {self.freqComboBox.currentText()} MHz"
        )
        self.ax.set_xlabel("X")
        self.ax.set_ylabel("Y")
        self.ax.set_zlabel("Z")
        self.canvas.draw()
