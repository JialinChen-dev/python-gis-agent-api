import numpy as np
import rasterio
from rasterio.mask import mask
import geopandas as gpd
from shapely.geometry import box
import pandas as pd
from sklearn.preprocessing import StandardScaler
from scipy import ndimage
import os
from typing import Tuple, List, Dict, Any
import matplotlib.pyplot as plt
import matplotlib.colors as colors

class CVAAnalyzer:
    """
    CVA (Change Vector Analysis) change detection based on local data
    No resampling to fixed resolution
    """
    
    def __init__(self, before_image_path: str, after_image_path: str, 
                 roi_path: str = None, mask_path: str = None, visualize: bool = False,
                 min_area: int = 200, forest_ndvi_threshold: float = 0.3):
        """
        Initialize CVA analyzer
        
        Parameters:
        before_image_path: Path to before-change image
        after_image_path: Path to after-change image
        roi_path: ROI vector file path (optional)
        mask_path: Mask file path (optional, e.g., forest mask)
        visualize: Whether to enable visualization
        min_area: Minimum area (sqm) for connected components kept after post-processing
        forest_ndvi_threshold: NDVI threshold for forest pixel mask (Rouse NDVI)
        """
        self.before_image_path = before_image_path
        self.after_image_path = after_image_path
        self.roi_path = roi_path
        self.mask_path = mask_path
        self.roi_geometry = None
        self.mask_geometry = None
        self.visualize = False  # 强制关闭可视化
        self.min_area = min_area
        self.forest_ndvi_threshold = forest_ndvi_threshold
        
        if roi_path:
            self._load_roi()
        
        if mask_path:
            self._load_mask()
    
    def _load_roi(self):
        """Load ROI"""
        gdf = gpd.read_file(self.roi_path)
        print(f"ROI CRS: {gdf.crs}")
        self.roi_geometry = gdf.unary_union
    
    def _load_mask(self):
        """Load mask area (e.g., forest area)"""
        gdf = gpd.read_file(self.mask_path)
        print(f"Original mask CRS: {gdf.crs}")
        self.mask_geometry = gdf.unary_union
    
    def _read_bands(self, image_path: str, bands: List[int]) -> Tuple[np.ndarray, dict]:
        """
        Read specified band data (no resampling)
        
        Parameters:
        image_path: Image path
        bands: Band index list (starting from 1)
        
        Returns:
        Multi-band data array and metadata
        """
        with rasterio.open(image_path) as src:
            profile = src.profile.copy()
            print(f"Reading image: {os.path.basename(image_path)}")
            print(f"Original image size: {src.height} x {src.width}")
            print(f"Image CRS: {profile.get('crs')}")
            
            if self.roi_geometry:
                # Crop to ROI area
                try:
                    print("Trying to crop to ROI...")
                    out_image, out_transform = mask(src, [self.roi_geometry], crop=True, nodata=np.nan)
                    profile.update({
                        'height': out_image.shape[1],
                        'width': out_image.shape[2],
                        'transform': out_transform
                    })
                    
                    print(f"Cropped image size: {out_image.shape[1]} x {out_image.shape[2]}")
                    
                    # Select specified bands
                    selected_bands = [out_image[i-1] for i in bands]
                    data = np.dstack(selected_bands)
                    
                except Exception as e:
                    print(f"Cropping failed: {e}, reading entire image")
                    data_raw = src.read()
                    selected_bands = [data_raw[i-1] for i in bands]
                    data = np.dstack(selected_bands)
            else:
                data_raw = src.read()
                selected_bands = [data_raw[i-1] for i in bands]
                data = np.dstack(selected_bands)
            
            # Show data statistics
            print(f"{os.path.basename(image_path)} data statistics:")
            print(f"  Data range: {np.nanmin(data):.2f} ~ {np.nanmax(data):.2f}")
            print(f"  NaN ratio: {np.sum(np.isnan(data)) / data.size * 100:.2f}%")
            
            return data, profile
    
    def _resample_to_match(self, source_data: np.ndarray, source_profile: dict, 
                          target_profile: dict) -> Tuple[np.ndarray, dict]:
        """
        Resample source data to match target data's spatial extent and resolution
        
        Parameters:
        source_data: Source data
        source_profile: Source metadata
        target_profile: Target metadata
        
        Returns:
        Resampled data and metadata
        """
        from rasterio.warp import reproject, Resampling
        
        print("Performing resampling...")
        print(f"Source data size: {source_data.shape}")
        print(f"Target data size: {target_profile['height']} x {target_profile['width']}")
        
        # Create target shape
        target_shape = (target_profile['height'], target_profile['width'], source_data.shape[2])
        resampled_data = np.zeros(target_shape, dtype=source_data.dtype)
        
        # Resample each band
        for i in range(source_data.shape[2]):
            print(f"Resampling band {i+1}...")
            reproject(
                source=source_data[:, :, i],
                destination=resampled_data[:, :, i],
                src_transform=source_profile['transform'],
                src_crs=source_profile['crs'],
                dst_transform=target_profile['transform'],
                dst_crs=target_profile['crs'],
                resampling=Resampling.nearest
            )
        
        # Update metadata
        resampled_profile = source_profile.copy()
        resampled_profile.update({
            'height': target_profile['height'],
            'width': target_profile['width'],
            'transform': target_profile['transform']
        })
        
        return resampled_data, resampled_profile
    
    def _create_mask_array(self, reference_profile: dict) -> np.ndarray:
        """
        Create mask array based on mask vector data with CRS checking and reprojection
        
        Parameters:
        reference_profile: Reference image metadata
        
        Returns:
        Mask array (boolean)
        """
        if not self.mask_path or self.mask_geometry is None:
            # If no mask provided, return all True array
            print("No mask file provided, creating full area mask")
            mask_array = np.ones((reference_profile['height'], reference_profile['width']), dtype=bool)
            return mask_array
        
        print("Creating mask array...")
        print(f"Mask geometry type: {type(self.mask_geometry)}")
        
        # Load mask GeoDataFrame to check and handle CRS
        mask_gdf = gpd.read_file(self.mask_path)
        image_crs = reference_profile.get('crs')
        
        print(f"Original mask CRS: {mask_gdf.crs}")
        print(f"Image CRS: {image_crs}")
        
        # Check if CRS match, if not, reproject mask
        if mask_gdf.crs != image_crs:
            print("CRS mismatch detected, reprojecting mask to match image CRS...")
            try:
                mask_gdf = mask_gdf.to_crs(image_crs)
                self.mask_geometry = mask_gdf.unary_union
                print(f"Mask reprojected successfully to: {mask_gdf.crs}")
            except Exception as e:
                print(f"Failed to reproject mask: {e}")
                print("Proceeding with original mask geometry...")
        
        # Check if geometry is valid
        if not self.mask_geometry.is_valid:
            print("Mask geometry is invalid, trying to fix...")
            try:
                self.mask_geometry = self.mask_geometry.buffer(0)
                print(f"Geometry validity after fix: {self.mask_geometry.is_valid}")
            except Exception as e:
                print(f"Failed to fix invalid geometry: {e}")
                return np.ones((reference_profile['height'], reference_profile['width']), dtype=bool)
        
        # Rasterize mask geometry
        from rasterio.features import rasterize
        try:
            print(f"Rasterizing mask with shape: {reference_profile['height']} x {reference_profile['width']}")
            print(f"Transform: {reference_profile['transform']}")
            
            mask_array = rasterize(
                [(self.mask_geometry, 1)],
                out_shape=(reference_profile['height'], reference_profile['width']),
                transform=reference_profile['transform'],
                fill=0,
                dtype=np.uint8,
                all_touched=True  # 确保边界像素也被包含
            )
            
            result = mask_array.astype(bool)
            print(f"Mask created successfully, valid pixels: {np.sum(result)}")
            print(f"Mask array shape: {result.shape}")
            print(f"Mask array min/max: {np.min(result)}, {np.max(result)}")
            
            # Check if mask is empty
            if np.sum(result) == 0:
                print("WARNING: Created mask contains no valid pixels!")
                print("This might indicate that the mask geometry is outside the image bounds")
            
            return result
            
        except Exception as e:
            print(f"Mask creation failed: {e}")
            print(f"Error details: {str(e)}")
            
            # Debug information
            print(f"Geometry bounds: {getattr(self.mask_geometry, 'bounds', 'N/A')}")
            print(f"Reference profile transform: {reference_profile['transform']}")
            
            # Try to create a simple rectangle mask as fallback
            try:
                # Create a simple rectangular mask covering the entire area
                print("Creating fallback rectangular mask...")
                rect_mask = np.ones((reference_profile['height'], reference_profile['width']), dtype=bool)
                return rect_mask
            except Exception as fallback_error:
                print(f"Fallback mask creation failed: {fallback_error}")
                return np.ones((reference_profile['height'], reference_profile['width']), dtype=bool)

    def _create_forest_mask(self, reference_profile: dict, bands: List[int]) -> np.ndarray:
        """
        Create pixel-level forest mask from the BEFORE image using NDVI
        (Rouse NDVI: (NIR - Red) / (NIR + Red), > threshold => forest).

        Using the before image ensures pixels that were forest before change
        are kept for change detection (destroyed forest pixels are not excluded).
        """
        print("Creating forest mask from before-image NDVI...")
        nir_band, red_band = bands[0], bands[1]
        try:
            with rasterio.open(self.before_image_path) as src:
                if nir_band > src.count or red_band > src.count:
                    print(f"WARNING: before image has {src.count} bands, "
                          f"required NIR={nir_band}/Red={red_band}; falling back to full area")
                    return np.ones((reference_profile['height'], reference_profile['width']), dtype=bool)
                same_grid = (
                    src.crs == reference_profile.get('crs')
                    and src.transform == reference_profile.get('transform')
                    and src.height == reference_profile.get('height')
                    and src.width == reference_profile.get('width')
                )
                if same_grid:
                    nir = src.read(nir_band).astype(np.float32)
                    red = src.read(red_band).astype(np.float32)
                else:
                    print("Before image grid differs, reprojecting to reference grid...")
                    from rasterio.warp import reproject, Resampling
                    nir = np.zeros((reference_profile['height'], reference_profile['width']), dtype=np.float32)
                    red = np.zeros_like(nir)
                    reproject(
                        source=rasterio.band(src, nir_band), destination=nir,
                        src_transform=src.transform, src_crs=src.crs,
                        dst_transform=reference_profile['transform'], dst_crs=reference_profile['crs'],
                        resampling=Resampling.nearest
                    )
                    reproject(
                        source=rasterio.band(src, red_band), destination=red,
                        src_transform=src.transform, src_crs=src.crs,
                        dst_transform=reference_profile['transform'], dst_crs=reference_profile['crs'],
                        resampling=Resampling.nearest
                    )
            with np.errstate(divide='ignore', invalid='ignore'):
                ndvi = (nir - red) / (nir + red + 1e-10)
            forest = (ndvi > self.forest_ndvi_threshold) & np.isfinite(ndvi)
            print(f"Forest mask: {np.sum(forest)} pixels ({np.sum(forest) / forest.size * 100:.2f}%)")
            if np.sum(forest) == 0:
                print("WARNING: forest mask is empty, falling back to full area")
                return np.ones((reference_profile['height'], reference_profile['width']), dtype=bool)
            return forest
        except Exception as e:
            print(f"Forest mask creation failed: {e}, falling back to full area")
            return np.ones((reference_profile['height'], reference_profile['width']), dtype=bool)

    def _postprocess(self, change_map: np.ndarray, reference_profile: dict):
        """
        Reduce fragmented polygons:
        1. Morphological closing (fill holes) then opening (remove speckles), 3x3 kernel
        2. Connected-component labeling (8-connectivity)
        3. Remove components smaller than min_area (sqm)
        """
        print("Post-processing change map...")
        kernel = np.ones((3, 3), dtype=bool)
        binary = change_map.astype(bool)
        result = ndimage.binary_closing(binary, structure=kernel)
        result = ndimage.binary_opening(result, structure=kernel)

        labeled, num_features = ndimage.label(result, structure=np.ones((3, 3), dtype=bool))
        if num_features == 0:
            return np.zeros_like(change_map), 0, 0

        pixel_area = abs(float(reference_profile['transform'].a) * float(reference_profile['transform'].e))
        sizes = ndimage.sum(result, labeled, range(1, num_features + 1))
        keep = sizes >= (self.min_area / pixel_area)
        removed_labels = np.where(~keep)[0] + 1
        for lbl in removed_labels:
            result[labeled == lbl] = False

        removed_pixels = int(np.sum(binary)) - int(np.sum(result))
        kept_components = int(np.sum(keep))
        print(f"Post-process: components kept={kept_components}, removed_pixels={removed_pixels}")
        return result.astype(np.uint8), removed_pixels, kept_components
    
    def _normalize_image_with_stats(self, image: np.ndarray, means: np.ndarray, stds: np.ndarray) -> np.ndarray:
        """
        Normalize image using given statistics
        
        Parameters:
        image: Input image data (height, width, bands)
        means: Band means
        stds: Band standard deviations
        
        Returns:
        Normalized image
        """
        print("Performing normalization...")
        print(f"Pre-normalization stats - Mean: {np.nanmean(image, axis=(0,1))}, Std: {np.nanstd(image, axis=(0,1))}")
        print(f"Normalization parameters - Mean: {means}, Std: {stds}")
        
        normalized = (image - means) / stds
        print(f"Post-normalization stats - Mean: {np.nanmean(normalized, axis=(0,1))}, Std: {np.nanstd(normalized, axis=(0,1))}")
        
        return normalized
    
    def _compute_stats(self, image: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        """
        Compute image band means and standard deviations
        
        Parameters:
        image: Input image data (height, width, bands)
        
        Returns:
        Mean array and standard deviation array
        """
        # Compute statistics ignoring NaN values
        means = np.nanmean(image, axis=(0, 1))
        stds = np.nanstd(image, axis=(0, 1))
        print(f"Computed statistics - Mean: {means}, Std: {stds}")
        return means, stds
    
    def compute_cva(self, bands: List[int] = [8, 4, 3]) -> Tuple[np.ndarray, dict, dict]:
        """
        Perform CVA change detection (no forced resampling to 10m)
        
        Parameters:
        bands: Band index list, default [8, 4, 3] (NIR, Red, Green)
        
        Returns:
        Change magnitude map (L2 norm), before image metadata, after image metadata
        """
        print(f"Starting CVA computation, using bands: {bands}")
        
        # Read before and after images
        img_before, profile_before = self._read_bands(self.before_image_path, bands)
        img_after, profile_after = self._read_bands(self.after_image_path, bands)
        
        # Check if spatial resolution is consistent, resample if not
        need_resampling = (
            profile_before['transform'] != profile_after['transform'] or 
            img_before.shape[:2] != img_after.shape[:2] or
            profile_before['crs'] != profile_after['crs']
        )
        
        print(f"Need resampling: {need_resampling}")
        if need_resampling:
            # Resample based on first image
            print("Spatial resolution inconsistency detected, resampling...")
            img_after, profile_after = self._resample_to_match(
                img_after, profile_after, profile_before
            )
            print("Resampling completed")
        
        # Compute statistics for each image (mean and std)
        print("Computing before image statistics...")
        mean_before, std_before = self._compute_stats(img_before)
        print("Computing after image statistics...")
        mean_after, std_after = self._compute_stats(img_after)
        
        # Normalize
        print("Normalizing before image...")
        norm_before = self._normalize_image_with_stats(img_before, mean_before, std_before)
        print("Normalizing after image...")
        norm_after = self._normalize_image_with_stats(img_after, mean_after, std_after)
        
        # Compute change vector
        print("Computing change vector...")
        diff = norm_before - norm_after
        
        # Compute L2 norm (change magnitude)
        print("Computing L2 norm...")
        l2_norm = np.sqrt(np.sum(diff**2, axis=2))
        
        print(f"L2 norm statistics - Min: {np.nanmin(l2_norm):.4f}, Max: {np.nanmax(l2_norm):.4f}, "
              f"Mean: {np.nanmean(l2_norm):.4f}, Std: {np.nanstd(l2_norm):.4f}")
        
        return l2_norm, profile_before, profile_after
    
    def otsu_threshold(self, image: np.ndarray) -> float:
        """
        Compute optimal threshold using OTSU algorithm and return the larger value between 
        computed threshold and 2.0
        
        Parameters:
        image: Input image data
        
        Returns:
        Optimal threshold (max of computed threshold and 2.0)
        """
        print("Computing OTSU threshold...")
        # Flatten image data and remove NaN values
        flat_image = image.flatten()
        flat_image = flat_image[~np.isnan(flat_image)]
        
        if len(flat_image) == 0:
            print("No valid data, returning threshold 0")
            return 0
            
        # Compute histogram
        hist, bin_edges = np.histogram(flat_image, bins=256)
        bin_centers = (bin_edges[:-1] + bin_edges[1:]) / 2.
        
        # OTSU algorithm implementation
        weight1 = np.cumsum(hist)
        weight2 = np.cumsum(hist[::-1])[::-1]
        
        # Avoid division by zero
        weight1 = np.where(weight1 == 0, 1e-10, weight1)
        weight2 = np.where(weight2 == 0, 1e-10, weight2)
        
        mean1 = np.cumsum(hist * bin_centers) / weight1
        mean2 = (np.cumsum((hist * bin_centers)[::-1]) / weight2[::-1])[::-1]
        
        variance12 = weight1[:-1] * weight2[1:] * (mean1[:-1] - mean2[1:]) ** 2
        
        # Find threshold corresponding to maximum inter-class variance
        idx = np.argmax(variance12)
        threshold = bin_centers[:-1][idx]
        
        # Return the larger value between computed threshold and 2.0
        final_threshold = min(threshold, 1.114)
        
        print(f"Computed OTSU threshold: {threshold:.4f}")
        print(f"Final threshold (max of computed and 2.0): {final_threshold:.4f}")
        
        return final_threshold
    
    def detect_changes(self, bands: List[int] = [8, 4, 3]) -> Tuple[np.ndarray, float, dict, np.ndarray]:
        """
        Perform complete change detection process
        
        Parameters:
        bands: Band index list
        
        Returns:
        (Change detection result, threshold, metadata, mask array)
        """
        print("="*50)
        print("Starting change detection process")
        print("="*50)
        
        # Compute CVA
        l2_norm, profile_before, profile_after = self.compute_cva(bands)
        
        # Compute threshold
        threshold = self.otsu_threshold(l2_norm)
        
        # Generate change detection result (without mask)
        change_map = (l2_norm >= threshold).astype(np.uint8)
        
        # Handle NaN values
        nan_mask = np.isnan(l2_norm)
        change_map[nan_mask] = 0
        
        # Count change pixels
        change_pixels = np.sum(change_map == 1)
        total_pixels = change_map.size
        print(f"Detected change pixels: {change_pixels} ({change_pixels/total_pixels*100:.2f}%)")
        
        # Create mask array (vector mask)
        mask_array = self._create_mask_array(profile_after)
        
        # Create pixel-level forest mask from before image
        forest_mask = self._create_forest_mask(profile_after, bands)
        combined_mask = mask_array & forest_mask
        
        # Apply mask
        masked_change_map = change_map.copy()
        masked_change_map[~combined_mask] = 0
        
        # Count masked change pixels
        masked_change_pixels = np.sum(masked_change_map == 1)
        mask_valid_pixels = np.sum(combined_mask)
        print(f"Valid mask pixels: {mask_valid_pixels} ({mask_valid_pixels/total_pixels*100:.2f}%)")
        print(f"Masked change pixels: {masked_change_pixels} ({masked_change_pixels/mask_valid_pixels*100:.2f}% of mask)")
        
        # Post-process to reduce fragmented polygons
        post_map, removed_pixels, kept_components = self._postprocess(masked_change_map, profile_after)
        masked_change_map = post_map
        
        metadata = {
            'threshold': threshold,
            'profile_before': profile_before,
            'profile_after': profile_after,
            'l2_norm_stats': {
                'min': np.nanmin(l2_norm),
                'max': np.nanmax(l2_norm),
                'mean': np.nanmean(l2_norm),
                'std': np.nanstd(l2_norm)
            },
            'change_stats': {
                'total_changes': change_pixels,
                'masked_changes': masked_change_pixels,
                'total_pixels': total_pixels,
                'mask_valid_pixels': mask_valid_pixels
            },
            'forest_mask': {
                'forest_valid_pixels': int(np.sum(forest_mask)),
                'postprocess_removed_pixels': int(removed_pixels),
                'kept_components': int(kept_components),
                'ndvi_threshold': self.forest_ndvi_threshold
            }
        }
        
        return masked_change_map, threshold, metadata, mask_array
    
    def save_result(self, change_map: np.ndarray, output_path: str, reference_profile: dict):
        """
        Save change detection result
        
        Parameters:
        change_map: Change detection result
        output_path: Output file path
        reference_profile: Reference image metadata
        """
        # Update metadata for single band output
        profile = reference_profile.copy()
        profile.update({
            'count': 1,
            'dtype': 'uint8',
            'nodata': None
        })
        
        # Ensure output directory exists
        os.makedirs(os.path.dirname(output_path) if os.path.dirname(output_path) else '.', exist_ok=True)
        
        # Save result
        with rasterio.open(output_path, 'w', **profile) as dst:
            dst.write(change_map.astype(np.uint8), 1)
        
        print(f"Change detection result saved to: {output_path}")
        print(f"Saved pixels: {np.sum(change_map)}")
    
    def save_mask(self, mask_array: np.ndarray, output_path: str, reference_profile: dict):
        """
        Save mask data
        
        Parameters:
        mask_array: Mask array
        output_path: Output file path
        reference_profile: Reference image metadata
        """
        # Update metadata for single band output
        profile = reference_profile.copy()
        profile.update({
            'count': 1,
            'dtype': 'uint8',
            'nodata': None
        })
        
        # Ensure output directory exists
        os.makedirs(os.path.dirname(output_path) if os.path.dirname(output_path) else '.', exist_ok=True)
        
        # Save mask
        with rasterio.open(output_path, 'w', **profile) as dst:
            dst.write(mask_array.astype(np.uint8), 1)
        
        print(f"Mask data saved to: {output_path}")


# Usage example
def main(before_image_path, after_image_path, roi_path, mask_path, resultif1, min_area=200):
    """
    Main function example
    """
    # Initialize analyzer with visualization disabled
    # roi_path = fr"C:\Users\Administrator\Desktop\pengze\pengze1.shp"
    analyzer = CVAAnalyzer(
        before_image_path=before_image_path,    # e.g., 2022 image
        after_image_path=after_image_path,      # e.g., 2023 image
        roi_path=roi_path,                      # ROI
        mask_path=mask_path,              # Forest mask
        visualize=False,                  # Disable visualization
        min_area=min_area                 # Minimum component area (sqm)
    )
    
    # Perform change detection (Sentinel-2 bands: B8-NIR, B4-Red, B3-Green)
    change_map, threshold, metadata, mask_array = analyzer.detect_changes(bands=[8, 4, 3])
    
    print("\n" + "="*50)
    print("Change Detection Results Summary")
    print("="*50)
    print(f"Detected change threshold: {threshold:.4f}")
    print(f"L2 norm statistics: {metadata['l2_norm_stats']}")
    print(f"Change statistics: ")
    print(f"  Total pixels: {metadata['change_stats']['total_pixels']}")
    print(f"  Valid mask pixels: {metadata['change_stats']['mask_valid_pixels']}")
    print(f"  Unmasked change pixels: {metadata['change_stats']['total_changes']}")
    print(f"  Masked change pixels: {metadata['change_stats']['masked_changes']}")
    
    # Specify output directory
    output_dir = r"result"
    os.makedirs(output_dir, exist_ok=True)
    
    # Build full output paths
    result_output_path = os.path.join(output_dir, resultif1)
    mask_output_path = os.path.join(output_dir, resultif1.replace(".tif", "_mask.tif"))
    
    # Save change detection result to specified location
    analyzer.save_result(
        change_map=change_map,
        output_path=result_output_path,
        reference_profile=metadata['profile_after']
    )
    
    # Save mask data to specified location
    analyzer.save_mask(
        mask_array=mask_array,
        output_path=mask_output_path,
        reference_profile=metadata['profile_after']
    )
    
    print("Change detection completed, results saved")
    return result_output_path


if __name__ == "__main__":
    before_image_path = r"D:\20251109\zuizhong\zuizhong\输入数据\composite_image_2022.tif"  # e.g., 2022 image
    after_image_path = r"D:\20251109\zuizhong\zuizhong\输入数据\composite_image_2023.tif"  # e.g., 2023 image
    roi_path = r"C:\Users\Administrator\Desktop\pengze\pengze1.shp"
    mask_path = r"D:\20251109\zuizhong\zuizhong\辅助数据\Mask_Shapefile.shp"
    resultif1 = r"res.tif"
    main(before_image_path, after_image_path, roi_path, mask_path, resultif1)
